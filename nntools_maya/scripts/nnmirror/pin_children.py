"""選択ジョイントの子をワールド空間の位置に固定したまま、ジョイントの TRS や jointOrient を編集できるようにするモード

モード中は選択ジョイントのアトリビュート変更を監視し、変更があれば子のワールド行列を記録時の値に戻す。
選択が変わると固定対象を新しい選択に切り替える。
"""
import maya.api.OpenMaya as om
import maya.cmds as cmds


RESTORE_CHUNK_NAME = "PinChildRestore"

# 変更されたら子を戻すアトリビュート
WATCH_ATTRIBUTES = {"translate", "rotate", "scale", "jointOrient"}

_active = False
_on_stop = None
_event_callback_ids = []
_node_callback_ids = []

# (子のフルパス, ワールド行列) のリスト。親から先に戻せるよう階層の浅い順に並べる
_pinned_children = []

_restore_pending = False


def is_active():
    """モード中かどうかを返す

    Returns:
        bool: モード中なら True
    """
    return _active


def start(on_stop=None):
    """モードを開始する

    Args:
        on_stop (callable, optional): モードが停止したときに引数なしで呼ばれる関数. Defaults to None.
    """
    global _active, _on_stop

    if _active:
        return

    _active = True
    _on_stop = on_stop

    _event_callback_ids.append(om.MEventMessage.addEventCallback("SelectionChanged", _on_selection_changed))
    _event_callback_ids.append(om.MSceneMessage.addCallback(om.MSceneMessage.kBeforeNew, _on_scene_change))
    _event_callback_ids.append(om.MSceneMessage.addCallback(om.MSceneMessage.kBeforeOpen, _on_scene_change))

    _update_targets()


def stop():
    """モードを停止する。モード中でなければ何もしない"""
    global _active, _on_stop, _restore_pending

    if not _active:
        return

    _active = False
    _restore_pending = False
    _remove_node_callbacks()
    _pinned_children.clear()

    om.MMessage.removeCallbacks(_event_callback_ids)
    _event_callback_ids.clear()

    on_stop = _on_stop
    _on_stop = None

    if on_stop:
        on_stop()


def _remove_node_callbacks():
    """選択ジョイントに登録したアトリビュート変更のコールバックを削除する"""
    if _node_callback_ids:
        om.MMessage.removeCallbacks(_node_callback_ids)
        _node_callback_ids.clear()


def _update_targets():
    """現在の選択ジョイントを監視対象にし、その子のワールド行列を記録する"""
    _remove_node_callbacks()
    _pinned_children.clear()

    joints = cmds.ls(selection=True, type="joint", long=True)

    for joint in joints:
        slist = om.MSelectionList()
        slist.add(joint)
        _node_callback_ids.append(om.MNodeMessage.addAttributeChangedCallback(slist.getDependNode(0), _on_attribute_changed))

        # 選択されている子は自身が編集対象なので固定しない
        for child in cmds.listRelatives(joint, children=True, type="transform", fullPath=True) or []:
            if child not in joints:
                _pinned_children.append((child, cmds.xform(child, query=True, matrix=True, worldSpace=True)))

    _pinned_children.sort(key=lambda x: x[0].count("|"))


def _restore_children():
    """固定している子のワールド行列を記録時の値に戻す。まとめて 1 回で Undo できるようにする"""
    global _restore_pending

    _restore_pending = False

    if not _active:
        return

    cmds.undoInfo(openChunk=True, chunkName=RESTORE_CHUNK_NAME)

    try:
        for child, matrix in _pinned_children:
            if cmds.objExists(child):
                _set_world_matrix(child, matrix)

    finally:
        cmds.undoInfo(closeChunk=True)


def _set_world_matrix(node, matrix):
    """ノードのワールド行列を設定する。Redo しても同じ値になるよう、ローカルの値を setAttr で書き込む

    xform のワールド行列指定は Redo すると元と違う値になるため、xform はローカルの値の計算だけに使う。

    Args:
        node (str): トランスフォームノード
        matrix (list[float]): ワールド行列の 16 要素
    """
    attributes = ["translate", "rotate", "scale", "shear"]
    before = {at: cmds.getAttr(f"{node}.{at}")[0] for at in attributes}

    # Undo キューに積まずに xform でローカルの値を求め、元の値に戻しておく
    undo_state = cmds.undoInfo(q=True, state=True)
    cmds.undoInfo(stateWithoutFlush=False)

    try:
        cmds.xform(node, matrix=matrix, worldSpace=True)
        after = {at: cmds.getAttr(f"{node}.{at}")[0] for at in attributes}

        for at, value in before.items():
            cmds.setAttr(f"{node}.{at}", *value)

    finally:
        cmds.undoInfo(stateWithoutFlush=undo_state)

    for at, value in after.items():
        cmds.setAttr(f"{node}.{at}", *value)


def _on_attribute_changed(msg, plug, other_plug, client_data):
    """選択ジョイントのアトリビュートが変わったら、子を戻す処理を遅延実行で予約する

    コールバックの中でシーンを変更しないよう遅延実行にし、ドラッグ中などに続けて呼ばれても予約は 1 つにまとめる。

    Args:
        msg (int): MNodeMessage.AttributeMessage のフラグ
        plug (om.MPlug): 変更されたプラグ
        other_plug (om.MPlug): 接続の相手側のプラグ
        client_data (object): 登録時のクライアントデータ
    """
    global _restore_pending

    if not msg & om.MNodeMessage.kAttributeSet:
        return

    # Undo / Redo による変更では戻さない。戻すと新しい操作が積まれて Redo キューが消える
    if _restore_pending or om.MGlobal.isUndoing() or om.MGlobal.isRedoing():
        return

    base_plug = plug.parent() if plug.isChild else plug

    if base_plug.partialName(useLongNames=True) not in WATCH_ATTRIBUTES:
        return

    _restore_pending = True
    cmds.evalDeferred(_restore_children)


def _on_selection_changed(*args):
    """選択が変わったら監視対象を切り替える

    Args:
        *args: MEventMessage から渡されるクライアントデータ
    """
    _update_targets()


def _on_scene_change(*args):
    """シーンを新規作成・オープンする前にモードを停止する

    Args:
        *args: MSceneMessage から渡されるクライアントデータ
    """
    stop()
