import copy
import re
import os
import sys
import traceback
import shutil
import tempfile
from xml.etree import ElementTree

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as cmds
import maya.mel as mel

import nnutil.core as nu
import nnutil.misc as nm
import nnutil.display as nd
import nnutil.ui as ui

import plugin_util.snapshotState as ss

from .fast_weight import FastWeightFile
from . import label_editor
from . import pin_children


window_name = "NN_Mirror"
window = None

color_pinning = (1.0, 0.6, 0.2)


def get_window():
    return window


def mirror_objects(objects=None, axis=0, direction=1, cut=False, center_tolerance=0.001):
    if cut:
        merge_mode = 0
    else:
        merge_mode = 1

    objects = cmds.ls(selection=True, flatten=True)

    # 名前の末尾が _asym のオブジェクトは非対称シンメトリ処理を行わない
    owner_names = {}
    asym_objects = []
    targets = []

    for item in objects:
        node_name = item.split('.')[0]

        if node_name not in owner_names:
            node = cmds.ls(node_name, long=True)[0]

            if cmds.objectType(node) == 'mesh':
                node = cmds.listRelatives(node, parent=True, fullPath=True)[0]

            owner_names[node_name] = node.split('|')[-1]

        owner_name = owner_names[node_name]

        if owner_name.endswith('_asym'):
            if owner_name not in asym_objects:
                asym_objects.append(owner_name)
        else:
            targets.append(item)

    if asym_objects:
        cmds.warning("_asym 付きオブジェクトのミラー処理をスキップしました: %s" % ", ".join(asym_objects))

    if not targets:
        return

    objects = targets

    if cmds.objectType(objects[0]) in ('transform', 'mesh'):
        # オブジェクトで反復
        for obj in objects:
            if cmds.listRelatives(obj, shapes=True):
                # シンメトリ面から誤差範囲内にある頂点の座標を 0 にする
                points = nu.get_points(obj, space=om.MSpace.kObject)

                for point in points:
                    if axis == 0 and abs(point.x) <= center_tolerance:
                        point.x = 0

                    if axis == 1 and abs(point.y) <= center_tolerance:
                        point.y = 0

                    if axis == 2 and abs(point.z) <= center_tolerance:
                        point.z = 0

                nu.set_points(obj, points=points, space=om.MSpace.kObject)

                # ミラーの実行
                cmds.polyMirrorFace(obj, cutMesh=1, axis=axis, axisDirection=direction, mergeMode=merge_mode, mergeThresholdType=1, mergeThreshold=0.01, mirrorAxis=1, mirrorPosition=0, smoothingAngle=180, flipUVs=0, ch=1)
                cmds.bakePartialHistory(obj, ppt=True)
    else:
        # コンポーネント
        cmds.polyMirrorFace(objects, cutMesh=1, axis=axis, axisDirection=direction, mergeMode=merge_mode, mergeThresholdType=1, mergeThreshold=0.01, mirrorAxis=1, mirrorPosition=0, smoothingAngle=180, flipUVs=0, ch=1)


def cut_half(axis=0, delete_positive=True):
    """選択オブジェクトをオブジェクト空間の指定軸 = 0 の平面で切断し、片側のフェースを削除する

    コンポーネント選択の場合はそのコンポーネントが属するオブジェクト全体を対象にする

    Args:
        axis (int): 切断する軸。0: X, 1: Y, 2: Z
        delete_positive (bool): True なら + 側、False なら - 側のフェースを削除する
    """
    # 軸ごとの、その軸 = 0 の平面になる polyCut の cutPlaneRotate
    cut_plane_rotations = {0: (0, 90, 0), 1: (90, 0, 0), 2: (0, 0, 0)}

    nodes = cmds.ls(selection=True, objectsOnly=True, long=True)
    transforms = []
    asym_objects = []

    for node in nodes:
        if cmds.objectType(node) == 'mesh':
            node = cmds.listRelatives(node, parent=True, fullPath=True)[0]

        # 名前の末尾が _asym のオブジェクトは非対称なので片面削除を行わない
        short_name = node.split('|')[-1]

        if short_name.endswith('_asym'):
            if short_name not in asym_objects:
                asym_objects.append(short_name)

            continue

        if node not in transforms and cmds.listRelatives(node, shapes=True, type='mesh'):
            transforms.append(node)

    if asym_objects:
        cmds.warning("_asym 付きオブジェクトの片面削除をスキップしました: %s" % ", ".join(asym_objects))

    for obj in transforms:
        cmds.polyCut(f"{obj}.f[*]", cutPlaneCenter=(0, 0, 0), cutPlaneRotate=cut_plane_rotations[axis], worldSpace=False, deleteFaces=False, extractFaces=False, constructionHistory=True)

        # 切断後のフェースは平面の片側に収まるので、中心の座標で削除側を判定する
        dag_path = om.MSelectionList().add(obj).getDagPath(0).extendToShape()
        it_poly = om.MItMeshPolygon(dag_path)
        delete_face_indices = []

        while not it_poly.isDone():
            coord = it_poly.center(om.MSpace.kObject)[axis]

            if (delete_positive and coord > 0) or (not delete_positive and coord < 0):
                delete_face_indices.append(it_poly.index())

            it_poly.next()

        if delete_face_indices:
            cmds.delete([f"{obj}.f[{fi}]" for fi in delete_face_indices])

        cmds.bakePartialHistory(obj, prePostDeformers=True)


# joint.side の値
JOINT_SIDE_LEFT = 1
JOINT_SIDE_RIGHT = 2

# joint.type の Other
JOINT_TYPE_OTHER = 18


def _get_joint_label(joint):
    """ジョイントのラベルを、対向ジョイントとの照合に使う値で返す

    Args:
        joint (str): ジョイント

    Returns:
        tuple[int, int, str]: side, type, otherType (type が Other 以外なら空文字)
    """
    side = cmds.getAttr(joint + ".side")
    joint_type = cmds.getAttr(joint + ".type")

    if joint_type == JOINT_TYPE_OTHER:
        return side, joint_type, cmds.getAttr(joint + ".otherType")

    return side, joint_type, ""


def _get_weighted_influences(obj, skincluster, components):
    """コンポーネントの頂点に 0 より大きいウェイトを持つインフルエンスを返す

    Args:
        obj (str): skinCluster を持つメッシュ
        skincluster (str): obj の skinCluster
        components (list[str]): obj のコンポーネント

    Returns:
        list[str]: インフルエンスのフルパス
    """
    vertices = cmds.ls(cmds.polyListComponentConversion(components, toVertex=True), flatten=True)
    indices = [int(re.search(r'\.vtx\[(\d+)\]$', vtx).group(1)) for vtx in vertices]

    slist = om.MSelectionList()
    slist.add(obj)
    slist.add(skincluster)
    dag_path = slist.getDagPath(0)
    fn_skin = oma.MFnSkinCluster(slist.getDependNode(1))

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(indices)
    weights, influence_count = fn_skin.getWeights(dag_path, vtx_comp)

    influences = [dp.fullPathName() for dp in fn_skin.influenceObjects()]
    weighted = set()

    for i, weight in enumerate(weights):
        if weight > 0:
            weighted.add(i % influence_count)

    return [influences[i] for i in sorted(weighted)]


def confirm_label_mirror():
    """Label でのウェイトミラーの前に、選択の Left/Right インフルエンスすべてに対向ラベルのインフルエンスがあるか調べる

    頂点などのコンポーネント選択ならその頂点にウェイトを持つインフルエンス、オブジェクト選択なら skinCluster の全インフルエンスを調べる。
    対向ジョイントは同じ skinCluster のインフルエンスから、side が逆で type (Other なら otherType) が同じものを探す。
    見つからないものがあれば、そのジョイント名を示して続行・ジョイントを選択・中止を選ばせる。ジョイントを選択した場合はミラーしない。

    Returns:
        bool: ミラーを実行してよければ True
    """
    # オブジェクトごとに、選択されたコンポーネントをまとめる。オブジェクト自体が選択されていれば None
    components_by_object = {}

    for item in cmds.ls(selection=True, long=True):
        node = item.split('.')[0]

        if not cmds.ls(cmds.listHistory(node), type="skinCluster"):
            continue

        if '.' not in item:
            components_by_object[node] = None

        elif components_by_object.get(node, []) is not None:
            components_by_object.setdefault(node, []).append(item)

    # 対向ラベルが見つからないジョイントのフルパス。メッセージでは Right を先に並べる
    missing_joints = {JOINT_SIDE_RIGHT: [], JOINT_SIDE_LEFT: []}

    for obj, components in components_by_object.items():
        skincluster = cmds.ls(cmds.listHistory(obj), type="skinCluster")[0]
        all_influences = cmds.ls(cmds.skinCluster(skincluster, q=True, influence=True), long=True)

        if components is None:
            targets = all_influences

        else:
            targets = _get_weighted_influences(obj, skincluster, components)

        labels = {inf: _get_joint_label(inf) for inf in all_influences if cmds.objectType(inf, isAType="joint")}
        existing_labels = set(labels.values())

        for inf in targets:
            if inf not in labels:
                continue

            side, joint_type, other_type = labels[inf]

            if side not in missing_joints:
                continue

            opposite_side = JOINT_SIDE_LEFT if side == JOINT_SIDE_RIGHT else JOINT_SIDE_RIGHT

            if (opposite_side, joint_type, other_type) not in existing_labels and inf not in missing_joints[side]:
                missing_joints[side].append(inf)

    missing = missing_joints[JOINT_SIDE_RIGHT] + missing_joints[JOINT_SIDE_LEFT]

    if not missing:
        return True

    proceed = "続行"
    select_joints = "ジョイントを選択"
    cancel = "中止"
    message = "対向ラベルが見つからないジョイントがあります。\n" + "\n".join(cmds.ls(missing))
    result = cmds.confirmDialog(title="Mirror Weight", message=message, button=[proceed, select_joints, cancel], defaultButton=cancel, cancelButton=cancel, dismissString=cancel)

    if result == select_joints:
        cmds.select(missing, replace=True)

    return result == proceed


def export_weight(objects=None, specified_name=None):
    """ウェイトをXMLでエクスポートする

    Args:
        objects (Transform or Mesh, optional): 対象のオブジェクト。省略時は選択オブジェクトを使用する. Defaults to None.
        specified_name (str, optional): ウェイトを書き出す際のファイル名。省略時はオブジェクト名。 Defaults to None.
    """
    # 選択復帰用
    current_selections = cmds.ls(selection=True)

    # オブジェクト未指定時は選択オブジェクトを使用する
    if not objects:
        objects = cmds.ls(selection=True, flatten=True)

        if not objects:
            raise(Exception("no targets"))

    # ウェイト用ディレクトリがなければ作成する
    currentScene = cmds.file(q=True, sn=True)
    dir = re.sub(r'/scenes/.+$', '/weights/', currentScene, 1)

    try:
        os.mkdir(dir)
    except:
        pass

    for obj in objects:
        # meshでなければskip
        if cmds.objectType(obj) not in ('transform', 'mesh'):
            continue

        skincluster_list = cmds.ls(cmds.listHistory(obj), type="skinCluster") or []
        skincluster = skincluster_list[0] if skincluster_list else ""

        # skincluster 無ければskip
        if skincluster == "":
            continue

        # エクスポートするファイル名の決定
        filename = ""

        if specified_name is None:
            filename = nu.get_basename(obj)

        else:
            filename = specified_name

        # エクスポート
        if nu.is_format_option_supported():
            cmd = 'deformerWeights -export -vc -weightPrecision 5 -weightTolerance 0.0000001 -deformer "%(skincluster)s" -format "XML" -path "%(dir)s" "%(filename)s.xml"' % locals()
        else:
            cmd = 'deformerWeights -export -vc -weightPrecision 5 -weightTolerance 0.0000001 -deformer %(skincluster)s -path "%(dir)s" "%(filename)s.xml"' % locals()

        try:
            mel.eval(cmd)
        except:
            print("Unable to export weights: " + obj)
            # エクスポートできないノードのスキップ
            pass

    # 選択復帰
    cmds.select(current_selections, replace=True)


# バインドメソッド
BM_INDEX = "index"
BM_NEAREST = "nearest"
BM_BARYCENTRIC = "barycentric"
BM_BILINEAR = "bilinear"
BM_OVER = "over"

# インフルエンス読み替えダイアログの結果
REMAP_OK = "ok"
REMAP_SKIP = "skip"
REMAP_ABORT = "abort"

# 読み替え先として不足ジョイントをシーンに作成することを示す選択肢
REMAP_ADD_TO_SCENE = "(シーンに追加する)"

# 読み替えで作成した不足ジョイントを入れるルートのグループ名
MISSING_INFLUENCES_GROUP = "missing_influences"


def _strip_namespace(path):
    """DAG パスの各階層の名前からネームスペースを除去する

    Args:
        path (str): ノード名または DAG パス

    Returns:
        str: ネームスペースを除去した名前またはパス
    """
    return "|".join(name.rpartition(":")[2] for name in path.split("|"))


def _partial_path_name(path):
    """DAG ノードを一意に特定できる最短のパスを取得する

    Args:
        path (str): DAG ノードのパス

    Returns:
        str: パーシャルパス
    """
    return om.MSelectionList().add(path).getDagPath(0).partialPathName()


def _find_influence_candidates(name, joints):
    """ウェイトファイルのインフルエンス名に対応するシーンのジョイントの候補を探す

    ネームスペースを除去したパス、同一ネームスペース内のショートネーム、ネームスペースを除去したショートネームの順に比較し、
    最初に一致するものがあった比較方法の候補を返す。

    Args:
        name (str): ウェイトファイル内のインフルエンス名
        joints (list[str]): シーンのジョイントのフルパス

    Returns:
        tuple[list[str], str]: 候補のジョイントのフルパスと、一致した比較方法の説明。一致するものが無ければ空のリストと空文字列
    """
    stripped_path = _strip_namespace(name)
    short_name = name.split("|")[-1]
    stripped_short_name = stripped_path.split("|")[-1]

    comparisons = [
        ("ネームスペースを除去して一致", lambda joint: _strip_namespace(joint).endswith("|" + stripped_path)),
        ("ショートネームで一致", lambda joint: joint.split("|")[-1] == short_name),
        ("ネームスペースを除去したショートネームで一致", lambda joint: _strip_namespace(joint.split("|")[-1]) == stripped_short_name),
    ]

    for description, comparison in comparisons:
        candidates = [joint for joint in joints if comparison(joint)]

        if candidates:

            return candidates, description

    return [], ""


def _create_missing_joint(name):
    """読み替え先の無いインフルエンスのジョイントを、ルートのグループの中に原点で作成する

    ジョイント名はインフルエンス名からパスとネームスペースを除去したもの。

    Args:
        name (str): ウェイトファイル内のインフルエンス名

    Returns:
        str: 作成したジョイントのフルパス
    """
    group = "|" + MISSING_INFLUENCES_GROUP

    if not cmds.objExists(group):
        group = cmds.ls(cmds.group(empty=True, name=MISSING_INFLUENCES_GROUP, world=True), long=True)[0]

    joint = cmds.createNode("joint", name=_strip_namespace(name).split("|")[-1], parent=group)

    return cmds.ls(joint, long=True)[0]


def _show_remap_dialog(title, rows, joints):
    """完全一致しないインフルエンスの読み替え先をユーザーに選ばせるダイアログを表示する

    候補がある行は候補と「シーンに追加する」から、候補が無い行はシーンの全ジョイントと「シーンに追加する」から選ぶ。

    Args:
        title (str): ダイアログのタイトル
        rows (list[tuple[tuple[str, int], str, list[str]]]): インフルエンスのキー、行に表示する名前、候補のジョイントのフルパスの組
        joints (list[str]): シーンのジョイントのフルパス

    Returns:
        tuple[str, dict[tuple[str, int], str]]: ダイアログの結果 (REMAP_OK / REMAP_SKIP / REMAP_ABORT) と、インフルエンスのキーから読み替え先のジョイントのフルパスまたは REMAP_ADD_TO_SCENE への対応
    """
    partial_names = {joint: _partial_path_name(joint) for joint in joints}
    menus = []
    selections = {}

    def on_ok(*args):
        for key, menu, path_by_label in menus:
            selections[key] = path_by_label[cmds.optionMenu(menu, q=True, value=True)]

        cmds.layoutDialog(dismiss=REMAP_OK)

    def build():
        form = cmds.setParent(q=True)
        message = cmds.text(label="完全一致するインフルエンスが無いため、読み替え先のジョイントを選んで下さい", align="left")
        scroll = cmds.scrollLayout(height=min(400, 30 * len(rows) + 10), childResizable=True)
        cmds.rowColumnLayout(numberOfColumns=2, columnSpacing=[(2, 10)], rowSpacing=[(1, 5)])

        for key, label, candidates in rows:
            cmds.text(label=label, align="left")
            menu = cmds.optionMenu()

            if candidates:
                items = candidates + [REMAP_ADD_TO_SCENE]
            else:
                items = [REMAP_ADD_TO_SCENE] + joints

            path_by_label = {}

            for item in items:
                item_label = partial_names.get(item, item)
                path_by_label[item_label] = item
                cmds.menuItem(label=item_label)

            menus.append((key, menu, path_by_label))

        cmds.setParent(form)
        buttons = cmds.rowLayout(numberOfColumns=3)
        cmds.button(label="OK", command=on_ok)
        cmds.button(label="このオブジェクトをスキップ", command=lambda *_: cmds.layoutDialog(dismiss=REMAP_SKIP))
        cmds.button(label="インポートを中止", command=lambda *_: cmds.layoutDialog(dismiss=REMAP_ABORT))
        cmds.formLayout(
            form,
            edit=True,
            attachForm=[(message, "top", 5), (message, "left", 5), (message, "right", 5), (scroll, "left", 5), (scroll, "right", 5), (buttons, "left", 5), (buttons, "bottom", 5)],
            attachControl=[(scroll, "top", 5, message), (scroll, "bottom", 5, buttons)],
            )

    result = cmds.layoutDialog(ui=build, title=title)

    # ウィンドウを閉じて終了した場合は中止として扱う
    if result not in (REMAP_OK, REMAP_SKIP):

        return REMAP_ABORT, {}

    return result, selections


def _resolve_influences(influences, cache, title):
    """ウェイトファイルのインフルエンス名をシーンのジョイントへ読み替える

    名前が完全一致するノードがあればそれを使う。完全一致しないものは候補が 1 つならそのジョイントに読み替えてメッセージを表示し、
    候補が複数あるか一致するものが無ければダイアログで読み替え先を選ばせる。
    ファイル内に同じ名前が複数ある場合は元は同じ名前の別のジョイントなので、完全一致や候補が 1 つでも自動では読み替えず、ダイアログで個別に選ばせる。
    「シーンに追加する」が選ばれたものはジョイントを作成して読み替え先にする。
    読み替え先は (名前, 同じ名前の中での出現順) をキーとして cache に記録し、同じキーは再度問い合わせない。

    Args:
        influences (list[str]): ウェイトファイル内のインフルエンス名 (ファイルの順)
        cache (dict[tuple[str, int], str]): インフルエンスのキーから読み替え先のノードのフルパスへの対応。この関数で追記する
        title (str): ダイアログのタイトル

    Returns:
        tuple[str, list[str]]: ダイアログの結果 (REMAP_OK / REMAP_SKIP / REMAP_ABORT) と、influences の各要素の読み替え先のノードのフルパス (influences と同じ順)
    """
    joints = cmds.ls(type="joint", long=True) or []
    keys = []
    occurrences = {}

    for name in influences:
        keys.append((name, occurrences.get(name, 0)))
        occurrences[name] = occurrences.get(name, 0) + 1

    rows = []
    auto_remapped = []

    for key in keys:
        if key in cache:
            continue

        name, index = key
        duplicated = occurrences[name] > 1
        nodes = cmds.ls(name, long=True) or []

        if len(nodes) == 1 and not duplicated:
            cache[key] = nodes[0]
            continue

        candidates, description = _find_influence_candidates(name, joints)

        if len(candidates) == 1 and not duplicated:
            cache[key] = candidates[0]
            auto_remapped.append((key, description))
        else:
            label = f"{name} ({index + 1}/{occurrences[name]})" if duplicated else name
            rows.append((key, label, candidates))

    if rows:
        result, selections = _show_remap_dialog(title, rows, joints)

        if result != REMAP_OK:

            return result, []

        for key, selection in selections.items():
            if selection == REMAP_ADD_TO_SCENE:
                selection = _create_missing_joint(key[0])

            cache[key] = selection

    for key, description in auto_remapped:
        om.MGlobal.displayInfo(f"{key[0]} -> {_partial_path_name(cache[key])} ({description})")

    if auto_remapped:
        om.MGlobal.displayInfo(f"{title}: {len(auto_remapped)} 件のインフルエンスを候補が 1 つだけのジョイントに読み替えました")

    return REMAP_OK, [cache[key] for key in keys]


def _rename_to_unique_names(paths):
    """ノードを UUID を付けた一意な名前に一時的にリネームする

    スクリプトが途中で止まっても元の名前が分かるよう、元の名前の後ろに UUID を付ける。
    親子関係にあるノードはリネームでフルパスが変わるため、ノードは UUID で引く。

    Args:
        paths (list[str]): リネームするノードのフルパス

    Returns:
        dict[str, tuple[str, str, str]]: 元のフルパスから、UUID・元の名前・リネーム後の名前の組への対応
    """
    uuids = {path: cmds.ls(path, uuid=True)[0] for path in paths}
    renamed = {}

    for path, uuid in uuids.items():
        name = path.split("|")[-1]
        unique_name = f"{name}__{uuid.replace('-', '_')}"
        cmds.rename(cmds.ls(uuid, long=True)[0], unique_name)
        renamed[path] = (uuid, name, unique_name)

    return renamed


def _restore_names(renamed):
    """_rename_to_unique_names でリネームしたノードを元の名前に戻す

    Args:
        renamed (dict[str, tuple[str, str, str]]): _rename_to_unique_names の返り値
    """
    for uuid, name, _ in renamed.values():
        cmds.rename(cmds.ls(uuid, long=True)[0], name)


def _write_remapped_weight_file(src_path, dst_path, sources):
    """XML ウェイトファイルのインフルエンス名を読み替えて書き出す

    同じインフルエンスへ読み替えた複数の weights 要素は、頂点ごとの値を合算して 1 つにまとめる。

    Args:
        src_path (str): 読み込む XML ウェイトファイルのパス
        dst_path (str): 書き出すファイルのパス
        sources (list[str]): weights 要素ごとの読み替え先の名前 (ファイルの順)
    """
    tree = ElementTree.parse(src_path)
    root = tree.getroot()
    merged_weights = {}

    for weights, source in zip(root.findall("weights"), sources):
        weights.set("source", source)

        if source not in merged_weights:
            merged_weights[source] = weights
            continue

        # ファイルに書かれていない頂点の値はその要素の defaultValue
        base = merged_weights[source]
        base_default = float(base.get("defaultValue"))
        default = float(weights.get("defaultValue"))
        base_values = {int(point.get("index")): float(point.get("value")) for point in base.findall("point")}
        values = {int(point.get("index")): float(point.get("value")) for point in weights.findall("point")}

        for point in base.findall("point"):
            base.remove(point)

        indices = sorted(set(base_values) | set(values))

        for index in indices:
            value = base_values.get(index, base_default) + values.get(index, default)
            ElementTree.SubElement(base, "point", {"index": str(index), "value": f"{value:.6f}"})

        base.set("defaultValue", f"{base_default + default:.6f}")
        base.set("size", str(len(indices)))
        base.set("max", str(indices[-1] if indices else 0))
        root.remove(weights)

    tree.write(dst_path, encoding="UTF-8", xml_declaration=True)


def _merge_weight_columns(values, targets, merged_influences):
    """インフルエンスごとのウェイトの列を読み替え先のインフルエンスの列に合算する

    Args:
        values (list[float]): 頂点ごとにファイルのインフルエンスの順で並んだウェイト
        targets (list[str]): values の列ごとの読み替え先の名前
        merged_influences (list[str]): 合算後の列に対応する読み替え先の名前

    Returns:
        om.MDoubleArray: 頂点ごとに merged_influences の順で並んだウェイト
    """
    count = len(targets)
    merged_count = len(merged_influences)
    merged_columns = [merged_influences.index(target) for target in targets]
    merged = [0.0] * (len(values) // count * merged_count)

    for base, merged_base in zip(range(0, len(values), count), range(0, len(merged), merged_count)):
        for column, merged_column in enumerate(merged_columns):
            merged[merged_base + merged_column] += values[base + column]

    return om.MDoubleArray(merged)


def _get_import_targets(objects):
    """インポート対象のオブジェクトと、部分インポートするオブジェクトごとの頂点を取得する

    objects を省略した場合は選択を使う。選択頂点はオブジェクトごとにまとめ、そのオブジェクトは選択頂点にだけインポートする。
    skinCluster を持たないメッシュは既存のウェイトが無く部分インポートできないため、全体にインポートするかを選ばせる。

    Args:
        objects (list[str] or None): 対象のオブジェクト。None なら選択を使用する

    Returns:
        tuple[list[str], dict[str, list[int]], list[str]] or None: 対象のオブジェクト、部分インポートするオブジェクトから頂点インデックスへの対応、全体にインポートすることにした skinCluster を持たないメッシュ。キャンセルされた場合は None
    """
    vertex_indices = {}

    if not objects:
        objects = cmds.ls(selection=True, flatten=True)

        if not objects:
            raise(Exception("no targets"))

        # 選択頂点はオブジェクトごとにまとめ、そのオブジェクトは選択頂点にだけインポートする
        targets = []

        for item in objects:
            match = re.match(r'^(.+)\.vtx\[(\d+)\]$', item)

            if match:
                node = match.group(1)

                if node not in vertex_indices:
                    vertex_indices[node] = []
                    targets.append(node)

                vertex_indices[node].append(int(match.group(2)))

            else:
                targets.append(item)

        objects = targets

    elif not isinstance(objects, list):
        raise(Exception())

    # skinCluster を持たないメッシュは既存のウェイトが無く部分インポートできないため、全体にインポートするかを選ばせる
    unskined_objects = [node for node in vertex_indices if not cmds.ls(cmds.listHistory(node), type="skinCluster")]

    if unskined_objects:
        import_all = "全体にインポートする"
        cancel = "キャンセル"
        result = cmds.confirmDialog(title="Import Weight", message="ウェイトを持たないメッシュに部分インポートを試みました", button=[import_all, cancel], cancelButton=cancel, dismissString=cancel)

        if result == cancel:

            return None

        for node in unskined_objects:
            del vertex_indices[node]

    return objects, vertex_indices, unskined_objects


def _warn_failed_imports(objects):
    """ウェイトをインポートできなかったオブジェクトをダイアログで知らせ、選べばそのオブジェクトを選択する

    Args:
        objects (list[str]): ウェイトをインポートできなかったオブジェクト
    """
    if not objects:

        return

    select_meshes = "メッシュを選択"
    close = "閉じる"
    message = "インポートに失敗したメッシュがあります。\n" + "\n".join(objects)
    result = cmds.confirmDialog(title="Import Weight", message=message, button=[select_meshes, close], defaultButton=close, cancelButton=close, dismissString=close)

    if result == select_meshes:
        cmds.select(objects, replace=True)


def import_weight(objects=None, method=BM_BILINEAR, specified_name=None, unbind=True, remap=False):
    """ウェイトをXMLからインポートする

    Args:
        objects (Transform or Mesh, optional): 対象のオブジェクト。省略時は選択オブジェクトを使用する. Defaults to None.
        method (str, optional): バインドメソッド. Defaults to BM_BILINEAR.
        specified_name (str, optional): ウェイトを読み込む際のファイル名。省略時はオブジェクト名。temp_mode よりも優先される. Defaults to None.
        remap (bool, optional): True なら名前が完全一致しないインフルエンスをダイアログで選んだジョイントへ読み替える. Defaults to False.
    """
    current_selections = cmds.ls(selection=True)
    import_targets = _get_import_targets(objects)

    if import_targets is None:

        return

    objects, vertex_indices, unskined_objects = import_targets

    currentScene = cmds.file(q=True, sn=True)
    dir = re.sub(r'/scenes/.+$', '/weights/', currentScene, 1)

    # 読み替え時はインフルエンス名を書き換えたウェイトファイルを一時ディレクトリに作ってインポートする
    import_dir = dir
    remap_cache = {}
    failed_objects = []

    if remap:
        import_dir = tempfile.mkdtemp().replace("\\", "/") + "/"

    for obj in objects:
        # meshでなければskip
        if cmds.objectType(obj) not in ('transform', 'mesh'):
            print(f"skip {obj}")
            continue

        # インポートするファイル名の決定
        if specified_name is None:
            filename = nu.get_basename(obj) + ".xml"
        else:
            if ".xml" in specified_name:
                filename = specified_name
            else:
                filename = specified_name + ".xml"

        # ウェイトファイルがあるオブジェクトだけ処理
        print(dir + filename)
        if nu.exist_file(dir, filename):
            # ウェイトファイル直接開いてインフルエンスリスト取得
            path = dir + filename
            with open(path) as f:
                xml = f.read()
                influence_list = re.findall(r'source="(.+?)"', xml)
                max_influence = 4

            if len(influence_list) == 0:
                failed_objects.append(obj)
                continue

            renamed = {}

            if remap:
                result, targets = _resolve_influences(influence_list, remap_cache, f"Import Weight: {filename}")

                if result == REMAP_ABORT:
                    failed_objects.extend(objects[objects.index(obj):])
                    break

                if result == REMAP_SKIP:
                    failed_objects.append(obj)
                    continue

                # deformerWeights は一意な短い名前でしかインフルエンスを照合できないため、インポートの間だけ読み替え先を一意な名前にする
                renamed = _rename_to_unique_names(list(dict.fromkeys(targets)))
                sources = [renamed[target][2] for target in targets]
                _write_remapped_weight_file(path, import_dir + filename, sources)
                influence_list = list(dict.fromkeys(sources))

            # インフルエンス名と一致するジョイントがシーン内に無ければ警告
            joints_not_exist = []
            for joint in influence_list:
                if not cmds.objExists(joint):
                    joints_not_exist.append(joint)

            if len(joints_not_exist) != 0:
                print("The following joints do not exist in the scene:")
                print(joints_not_exist)

            if obj in vertex_indices:
                _import_weight_partial(obj, vertex_indices[obj], nu.list_diff(influence_list, joints_not_exist), import_dir, filename, method)
                _restore_names(renamed)
                continue

            # バインド済なら一度アンバインドする
            # 全体へのインポートを選んだ skinCluster を持たないメッシュは、バインドしないとインポート先が無い
            if unbind or obj in unskined_objects:
                skincluster_list = cmds.ls(cmds.listHistory(obj), type="skinCluster") or []
                skincluster = skincluster_list[0] if skincluster_list else ""
                if skincluster != "":
                    # インフルエンスが複数のメッシュのバインドポーズに属すとインフルエンスからは引けないため、skinCluster のバインドポーズを使う
                    # バインドポーズが無い場合は今のポーズのままアンバインドする
                    bind_poses = cmds.listConnections(skincluster + ".bindPose", type="dagPose")

                    if bind_poses:
                        cmds.dagPose(name=bind_poses[0], restore=True)

                    cmds.skinCluster(obj, e=True, unbind=True)

                # ウェイトファイルに保存されていたインフルエンスだけで改めてバインドする
                try:
                    cmds.select(cl=True)
                    cmds.select(obj, add=True)
                    for joint in nu.list_diff(influence_list, joints_not_exist):
                        cmds.select(joint, add=True)
                    skincluster = cmds.skinCluster(tsb=True, mi=max_influence, obeyMaxInfluences=False)

                except:
                    print(f"bind error: {obj}")
                    failed_objects.append(obj)
                    _restore_names(renamed)
                    continue

            # インポート
            cmds.deformerWeights(filename, im=True, method=method, deformer=skincluster, path=import_dir)
            cmds.skinCluster(skincluster, e=True, forceNormalizeWeights=True)
            _restore_names(renamed)

        else:
            failed_objects.append(obj)

    if remap:
        shutil.rmtree(import_dir, ignore_errors=True)

    cmds.select(current_selections, replace=True)
    _warn_failed_imports(failed_objects)


def _import_weight_partial(obj, vertex_indices, influences, dir, filename, method):
    """バインド済みのオブジェクトの指定頂点にだけウェイトファイルのウェイトをインポートし、他の頂点は現在のウェイトを維持する

    ファイルのインフルエンスのうち skinCluster に無いものは追加するため、インフルエンスは現在のものとファイルのものの和集合になる。

    Args:
        obj (str): 対象のオブジェクト。skinCluster を持つこと
        vertex_indices (list[int]): インポートする頂点のインデックス
        influences (list[str]): ウェイトファイルのインフルエンスのうちシーンに存在するもの
        dir (str): ウェイトファイルのディレクトリ
        filename (str): ウェイトファイル名
        method (str): バインドメソッド
    """
    skincluster = cmds.ls(cmds.listHistory(obj), type="skinCluster")[0]

    slist = om.MSelectionList()
    slist.add(obj)
    slist.add(skincluster)
    dp_obj = slist.getDagPath(0)
    fn_skin = oma.MFnSkinCluster(slist.getDependNode(1))

    # 足りないインフルエンスを weight 0 で追加し、現在のウェイトを変えずに和集合の列順で取得できるようにする
    current_influences = [dp.partialPathName() for dp in fn_skin.influenceObjects()]
    missing = nu.list_diff(influences, current_influences)

    if missing:
        cmds.skinCluster(skincluster, e=True, addInfluence=missing, weight=0)

    all_influences = current_influences + missing
    index_by_name = {dp.partialPathName(): fn_skin.indexForInfluenceObject(dp) for dp in fn_skin.influenceObjects()}
    influence_indices = om.MIntArray([index_by_name[influence] for influence in all_influences])

    fn_comp = om.MFnSingleIndexedComponent()
    all_vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.setCompleteData(om.MFnMesh(dp_obj).numVertices)

    weights = list(fn_skin.getWeights(dp_obj, all_vtx_comp, influence_indices))

    # deformerWeights は全頂点を書き換えるので、インポート結果から選択頂点の分だけを取り出して現在のウェイトに上書きする
    normalize_weights = cmds.getAttr(skincluster + ".normalizeWeights")
    cmds.setAttr(skincluster + ".normalizeWeights", 0)
    cmds.deformerWeights(filename, im=True, method=method, deformer=skincluster, path=dir)
    imported_weights = fn_skin.getWeights(dp_obj, all_vtx_comp, influence_indices)

    count = len(all_influences)
    file_columns = {i for i, influence in enumerate(all_influences) if influence in influences}

    for vertex_index in vertex_indices:
        base = vertex_index * count

        # ファイルに無いインフルエンスのウェイトは残さない
        row = [imported_weights[base + c] if c in file_columns else 0.0 for c in range(count)]
        total = sum(row)

        # ファイルにウェイトが無い頂点は 0 にせず現在のウェイトを維持する
        if total > 0:
            weights[base:base + count] = [w / total for w in row]

    fn_skin.setWeights(dp_obj, all_vtx_comp, influence_indices, om.MDoubleArray(weights), normalize=False)
    cmds.setAttr(skincluster + ".normalizeWeights", normalize_weights)


def fast_export_weight(objects=None, specified_name=None):
    """ウェイトを API で取得して独自バイナリ形式でエクスポートする

    Args:
        objects (Transform or Mesh, optional): 対象のオブジェクト。省略時は選択オブジェクトを使用する. Defaults to None.
        specified_name (str, optional): ウェイトを書き出す際のファイル名。省略時はオブジェクト名。 Defaults to None.
    """
    if not objects:
        objects = cmds.ls(selection=True, flatten=True)

        if not objects:
            raise(Exception("no targets"))

    # 保存先がシーンのパスから決まるため未保存のシーンでは実行できない
    currentScene = cmds.file(q=True, sn=True)

    if not currentScene:
        om.MGlobal.displayWarning("シーンを保存してから実行して下さい")
        return

    # ウェイト用ディレクトリがなければ作成する
    dir = re.sub(r'/scenes/.+$', '/weights/', currentScene, 1)

    try:
        os.mkdir(dir)
    except:
        pass

    for obj in objects:
        # meshでなければskip
        if cmds.objectType(obj) not in ('transform', 'mesh'):
            continue

        skincluster_list = cmds.ls(cmds.listHistory(obj), type="skinCluster") or []

        # skincluster 無ければskip
        if not skincluster_list:
            continue

        skincluster = skincluster_list[0]

        # エクスポートするファイル名の決定
        if specified_name is None:
            filename = nu.get_basename(obj) + FastWeightFile.EXTENSION
        else:
            filename = specified_name + FastWeightFile.EXTENSION

        # API でウェイトとインフルエンスを取得
        slist = om.MSelectionList()
        slist.add(obj)
        slist.add(skincluster)
        dp_obj = slist.getDagPath(0)
        fn_skin = oma.MFnSkinCluster(slist.getDependNode(1))

        weights = fn_skin.getWeights(dp_obj, om.MObject.kNullObj)[0]
        influences = [dp.partialPathName() for dp in fn_skin.influenceObjects()]
        vertex_count = om.MFnMesh(dp_obj).numVertices
        max_influences = cmds.getAttr(skincluster + ".maxInfluences")
        maintain_max_influences = cmds.getAttr(skincluster + ".maintainMaxInfluences")

        # エクスポート
        FastWeightFile(influences, weights, vertex_count, max_influences, maintain_max_influences).write(dir + filename)
        om.MGlobal.displayInfo(f"ウェイトエクスポート完了: {dir + filename}")


def _set_weights_partial(obj, vertex_indices, influences, weights):
    """バインド済みのオブジェクトの指定頂点にだけウェイトを設定し、他の頂点は現在のウェイトを維持する

    influences のうち skinCluster に無いものは weight 0 で追加するため、インフルエンスは現在のものと influences の和集合になる。
    指定頂点のウェイトは influences だけにして正規化する。weights の合計が 0 の頂点は現在のウェイトを維持する。

    Args:
        obj (str): 対象のオブジェクト。skinCluster を持つこと
        vertex_indices (list[int]): ウェイトを設定する頂点のインデックス
        influences (list[str]): weights の列に対応するインフルエンス名。シーンに存在するもの
        weights (list[float]): 全頂点について、頂点ごとに influences の順で並んだウェイト
    """
    skincluster = cmds.ls(cmds.listHistory(obj), type="skinCluster")[0]

    slist = om.MSelectionList()
    slist.add(obj)
    slist.add(skincluster)
    dp_obj = slist.getDagPath(0)
    fn_skin = oma.MFnSkinCluster(slist.getDependNode(1))

    # 足りないインフルエンスを weight 0 で追加し、現在のウェイトを変えずに和集合の列順で取得できるようにする
    current_influences = [dp.partialPathName() for dp in fn_skin.influenceObjects()]
    missing = nu.list_diff(influences, current_influences)

    if missing:
        cmds.skinCluster(skincluster, e=True, addInfluence=missing, weight=0)

    all_influences = current_influences + missing
    index_by_name = {dp.partialPathName(): fn_skin.indexForInfluenceObject(dp) for dp in fn_skin.influenceObjects()}
    influence_indices = om.MIntArray([index_by_name[influence] for influence in all_influences])

    fn_comp = om.MFnSingleIndexedComponent()
    all_vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.setCompleteData(om.MFnMesh(dp_obj).numVertices)

    current_weights = list(fn_skin.getWeights(dp_obj, all_vtx_comp, influence_indices))

    count = len(all_influences)
    file_count = len(influences)
    columns = [all_influences.index(influence) for influence in influences]

    for vertex_index in vertex_indices:
        row = [weights[i] for i in range(vertex_index * file_count, (vertex_index + 1) * file_count)]
        total = sum(row)

        # ファイルにウェイトが無い頂点は 0 にせず現在のウェイトを維持する
        if total > 0:
            base = vertex_index * count
            current_weights[base:base + count] = [0.0] * count

            for column, weight in zip(columns, row):
                current_weights[base + column] = weight / total

    # ウェイトは正規化済みなので、Maya の正規化による誤差の修正を避けるため設定中は正規化を無効にする
    normalize_weights = cmds.getAttr(skincluster + ".normalizeWeights")
    cmds.setAttr(skincluster + ".normalizeWeights", 0)
    fn_skin.setWeights(dp_obj, all_vtx_comp, influence_indices, om.MDoubleArray(current_weights), normalize=False)
    cmds.setAttr(skincluster + ".normalizeWeights", normalize_weights)


def fast_import_weight(objects=None, specified_name=None, remap=False):
    """独自バイナリ形式のウェイトファイルからインフルエンスを取得して再バインドし、API でウェイトを設定する

    頂点を選択して実行した場合は再バインドせず、選択頂点にだけウェイトを設定する。

    Args:
        objects (Transform or Mesh, optional): 対象のオブジェクト。省略時は選択オブジェクトを使用する. Defaults to None.
        specified_name (str, optional): ウェイトを読み込む際のファイル名。省略時はオブジェクト名。 Defaults to None.
        remap (bool, optional): True なら名前が完全一致しないインフルエンスをダイアログで選んだジョイントへ読み替える. Defaults to False.
    """
    current_selections = cmds.ls(selection=True)
    import_targets = _get_import_targets(objects)

    if import_targets is None:

        return

    objects, vertex_indices, _ = import_targets

    # 読み込み元がシーンのパスから決まるため未保存のシーンでは実行できない
    currentScene = cmds.file(q=True, sn=True)

    if not currentScene:
        om.MGlobal.displayWarning("シーンを保存してから実行して下さい")
        return

    dir = re.sub(r'/scenes/.+$', '/weights/', currentScene, 1)
    remap_cache = {}
    failed_objects = []

    for obj in objects:
        # meshでなければskip
        if cmds.objectType(obj) not in ('transform', 'mesh'):
            print(f"skip {obj}")
            continue

        # インポートするファイル名の決定
        if specified_name is None:
            filename = nu.get_basename(obj) + FastWeightFile.EXTENSION
        else:
            filename = specified_name + FastWeightFile.EXTENSION

        # ウェイトファイルがあるオブジェクトだけ処理
        print(dir + filename)
        if not nu.exist_file(dir, filename):
            failed_objects.append(obj)
            continue

        weight_file = FastWeightFile.read(dir + filename)

        if len(weight_file.influences) == 0:
            failed_objects.append(obj)
            continue

        # 頂点インデックスでウェイトを設定するため頂点数が異なるメッシュには適用しない
        slist = om.MSelectionList()
        slist.add(obj)
        dp_obj = slist.getDagPath(0)
        fn_mesh = om.MFnMesh(dp_obj)

        if fn_mesh.numVertices != weight_file.vertex_count:
            print(f"vertex count mismatch: {obj} (file: {weight_file.vertex_count}, mesh: {fn_mesh.numVertices})")
            failed_objects.append(obj)
            continue

        # インフルエンス名と一致するジョイントがシーン内に無ければ警告
        joints_not_exist = []

        if remap:
            result, targets = _resolve_influences(weight_file.influences, remap_cache, f"Fast Import: {filename}")

            if result == REMAP_ABORT:
                failed_objects.extend(objects[objects.index(obj):])
                break

            if result == REMAP_SKIP:
                failed_objects.append(obj)
                continue

            # 作成したジョイントで既存の名前が一意でなくなる場合があるため、パーシャルパスは読み替え先が全て決まってから求める
            targets = [_partial_path_name(target) for target in targets]

        else:
            for joint in weight_file.influences:
                if not cmds.objExists(joint):
                    joints_not_exist.append(joint)

            if len(joints_not_exist) != 0:
                print("The following joints do not exist in the scene:")
                print(joints_not_exist)

        if remap:
            joints = list(dict.fromkeys(targets))
        else:
            joints = nu.list_diff(weight_file.influences, joints_not_exist)

        # シーンに無いインフルエンスの列を除いたウェイトを作る
        if remap:
            weights = _merge_weight_columns(weight_file.weights, targets, joints)
        elif joints_not_exist:
            count = len(weight_file.influences)
            columns = [i for i, name in enumerate(weight_file.influences) if name not in joints_not_exist]
            values = weight_file.weights
            weights = om.MDoubleArray([values[base + c] for base in range(0, len(values), count) for c in columns])
        else:
            weights = om.MDoubleArray(weight_file.weights)

        if obj in vertex_indices:
            _set_weights_partial(obj, vertex_indices[obj], joints, weights)
            om.MGlobal.displayInfo(f"ウェイトインポート完了: {dir + filename}")
            continue

        # バインド済なら一度アンバインドする
        skincluster_list = cmds.ls(cmds.listHistory(obj), type="skinCluster") or []
        if skincluster_list:
            # インフルエンスが複数のメッシュのバインドポーズに属すとインフルエンスからは引けないため、skinCluster のバインドポーズを使う
            # バインドポーズが無い場合は今のポーズのままアンバインドする
            bind_poses = cmds.listConnections(skincluster_list[0] + ".bindPose", type="dagPose")

            if bind_poses:
                cmds.dagPose(name=bind_poses[0], restore=True)

            cmds.skinCluster(obj, e=True, unbind=True)

        # ウェイトファイルに保存されていたインフルエンスだけで改めてバインドする
        try:
            skincluster = cmds.skinCluster(joints, obj, toSelectedBones=True, maximumInfluences=weight_file.max_influences, obeyMaxInfluences=False)[0]

        except:
            print(f"bind error: {obj}")
            failed_objects.append(obj)
            continue

        cmds.setAttr(skincluster + ".maxInfluences", weight_file.max_influences)
        cmds.setAttr(skincluster + ".maintainMaxInfluences", weight_file.maintain_max_influences)

        # ウェイトの列順 (ジョイント名) に対応するインフルエンスインデックスを名前で引く
        fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(skincluster).getDependNode(0))
        index_by_name = {dp.partialPathName(): fn_skin.indexForInfluenceObject(dp) for dp in fn_skin.influenceObjects()}
        influence_indices = om.MIntArray([index_by_name[joint] for joint in joints])

        fn_comp = om.MFnSingleIndexedComponent()
        all_vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
        fn_comp.setCompleteData(fn_mesh.numVertices)

        # インポート
        fn_skin.setWeights(dp_obj, all_vtx_comp, influence_indices, weights, normalize=False)
        cmds.skinCluster(skincluster, e=True, forceNormalizeWeights=True)
        om.MGlobal.displayInfo(f"ウェイトインポート完了: {dir + filename}")

    cmds.select(current_selections, replace=True)
    _warn_failed_imports(failed_objects)


def _get_pose_world_matrices(pose):
    """dagPose に記録されたメンバーごとのワールド行列を取得する

    Args:
        pose (str): dagPose ノード名

    Returns:
        dict[str, om.MMatrix]: メンバー名をキーとするワールド行列
    """
    matrices = {}

    for i in cmds.getAttr(pose + ".members", multiIndices=True) or []:
        members = cmds.listConnections(f"{pose}.members[{i}]", source=True, destination=False) or []

        if members:
            matrices[members[0]] = om.MMatrix(cmds.getAttr(f"{pose}.worldMatrix[{i}]"))

    return matrices


def _is_same_poses(poses):
    """複数の dagPose で共通するメンバーのワールド行列がすべて一致するかを判定する

    Args:
        poses (list[str]): dagPose ノード名のリスト

    Returns:
        bool: 不一致のメンバーが無ければ True
    """
    pose_matrices = [_get_pose_world_matrices(pose) for pose in poses]

    for i, matrices_a in enumerate(pose_matrices):
        for matrices_b in pose_matrices[i + 1:]:
            for member in matrices_a.keys() & matrices_b.keys():
                if not matrices_a[member].isEquivalent(matrices_b[member], 1e-6):

                    return False

    return True


def combine_skined_mesh(objects=None, target=None):
    """指定したオブジェクトをウェイトを維持して結合する。

    バインド済みのメッシュが含まれる場合は、ウェイトを取得してからアンバインドして結合し、全インフルエンスでバインドし直してウェイトを復帰する。
    バインド済みのメッシュとそうでないメッシュが混在していた場合、非バインドメッシュのウェイトは最初の skinCluster の第一インフルエンスに 100% 割り当てる。

    Args:
        objects (list[Mesh or Transform], optional): 結合対象のオブジェクト. Defaults to None.
        target (str, optional): 結合後のオブジェクトにするグループ。結合したメッシュのシェイプをこのノードの直下に置き、配下の空のグループを削除する。
            省略時は最後のオブジェクトの名前と親を使う. Defaults to None.
    """
    if not objects:
        objects = cmds.ls(selection=True, flatten=True)

        if not objects:
            raise(Exception())

    elif not isinstance(objects, list):
        raise(Exception())

    objects = cmds.ls(objects, long=True)
    all_meshes = []

    for obj in objects:
        meshes = cmds.listRelatives(obj, allDescendents=True, noIntermediate=True, type='mesh', fullPath=True) or []
        all_meshes.extend(meshes)

    # 使われていない Orig シェイプは結合されずに残り、トランスフォームが消えなくなるので先に削除する
    # アンバインドすると使用中の Orig も接続が切れるので、その前に行う
    for transform in set(cmds.listRelatives(all_meshes, parent=True, fullPath=True) or []):
        for shape in cmds.listRelatives(transform, shapes=True, type='mesh', fullPath=True) or []:
            if cmds.getAttr(shape + ".intermediateObject") and not cmds.listConnections([shape + ".outMesh", shape + ".worldMesh"], source=False, destination=True):
                cmds.delete(shape)

    skined_meshes = []

    for mesh in all_meshes:
        if cmds.listConnections(mesh, type='skinCluster'):
            skined_meshes.append(mesh)

    name = objects[-1].split('|')[-1]
    parent_list = cmds.listRelatives(objects[-1], parent=True, fullPath=True)
    parent = parent_list[0] if parent_list else None

    if skined_meshes:
        # polyUnite は渡した順に頂点を並べるため、メッシュごとのウェイトを共通のインフルエンス順で取得して連結すれば結合後のウェイトになる
        skinclusters = {mesh: cmds.ls(cmds.listHistory(mesh), type='skinCluster')[0] for mesh in skined_meshes}

        # 内容の異なるバインドポーズがある場合は、ジョイントをどのバインドポーズの姿勢に戻してバインドし直すかを選ばせる
        bind_poses = []
        for mesh in skined_meshes:
            for pose in cmds.listConnections(skinclusters[mesh] + ".bindPose", type="dagPose") or []:
                if pose not in bind_poses:
                    bind_poses.append(pose)

        selected_pose = None

        if not _is_same_poses(bind_poses):
            cancel = "キャンセル"
            result = cmds.confirmDialog(title="Combine", message="複数のバインドポーズを持つメッシュを結合しようとしています。", button=bind_poses + [cancel], cancelButton=cancel, dismissString=cancel)

            if result == cancel:

                return

            selected_pose = result
            cmds.dagPose(name=selected_pose, restore=True)
        first_skincluster = skinclusters[skined_meshes[0]]
        max_influences = cmds.getAttr(first_skincluster + ".maxInfluences")
        maintain_max_influences = cmds.getAttr(first_skincluster + ".maintainMaxInfluences")

        # 先頭は最初の skinCluster のインフルエンス順にし、非バインドメッシュに割り当てる第一インフルエンスを列 0 にする
        # バインドし直す際にバインド時の状態を復元するため、インフルエンスごとの bindPreMatrix を最初に見つかった skinCluster から取得しておく
        all_influences = []
        bind_pre_matrices = {}
        for mesh in skined_meshes:
            fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(skinclusters[mesh]).getDependNode(0))
            for dp in fn_skin.influenceObjects():
                influence = dp.partialPathName()
                if influence not in all_influences:
                    all_influences.append(influence)
                    bind_pre_matrices[influence] = cmds.getAttr(f"{skinclusters[mesh]}.bindPreMatrix[{fn_skin.indexForInfluenceObject(dp)}]")

        # 和集合のうち足りないインフルエンスを追加して、すべての skinCluster から同じ列順でウェイトを取得できるようにする
        for mesh in skined_meshes:
            skincluster = skinclusters[mesh]
            missing = nu.list_diff(all_influences, cmds.skinCluster(skincluster, q=True, influence=True))
            if missing:
                cmds.skinCluster(skincluster, e=True, addInfluence=missing, weight=0)

        all_weights = []

        for mesh in all_meshes:
            dp_mesh = om.MGlobal.getSelectionListByName(mesh).getDagPath(0)
            vertex_count = om.MFnMesh(dp_mesh).numVertices
            fn_comp = om.MFnSingleIndexedComponent()
            all_vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
            fn_comp.setCompleteData(vertex_count)

            if mesh in skinclusters:
                fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(skinclusters[mesh]).getDependNode(0))
                index_by_name = {dp.partialPathName(): fn_skin.indexForInfluenceObject(dp) for dp in fn_skin.influenceObjects()}
                influence_indices = om.MIntArray([index_by_name[influence] for influence in all_influences])
                all_weights.extend(fn_skin.getWeights(dp_mesh, all_vtx_comp, influence_indices))

            else:
                # 非バインドメッシュは最初の skinCluster の第一インフルエンスに 100% 割り当てる
                row = [1.0] + [0.0] * (len(all_influences) - 1)
                all_weights.extend(row * vertex_count)

        # ウェイトは取得済みなのでアンバインドして静的なメッシュとして結合する
        # アンバインドするとジョイントのポーズに関わらずバインド前の形状に戻る
        for mesh in skined_meshes:
            cmds.skinCluster(skinclusters[mesh], e=True, unbind=True)

    object, node = cmds.polyUnite(all_meshes, ch=1, mergeUVSets=1, objectPivot=True)

    if target:
        target = cmds.ls(target, long=True)[0]

        # 履歴を消すと元のメッシュが消えて空になったグループが Maya に削除されるので、先に結合結果をグループの下に入れておく
        object = cmds.parent(object, target)[0]
        cmds.delete(object, constructionHistory=True)

        # 見た目を変えずに頂点をグループの空間に移し、シェイプだけをグループの直下に付け替える
        cmds.makeIdentity(object, apply=True, translate=True, rotate=True, scale=True)
        shape = cmds.listRelatives(object, shapes=True, fullPath=True)[0]
        cmds.parent(shape, target, shape=True, relative=True)
        cmds.delete(object)

        # 子孫に transform しか持たない空のグループを、子から先に削除する
        descendants = cmds.listRelatives(target, allDescendents=True, type="transform", fullPath=True) or []
        descendants.sort(key=lambda x: x.count('|'), reverse=True)

        for descendant in descendants:
            if not cmds.objExists(descendant) or cmds.objectType(descendant) != "transform":
                continue

            if all(cmds.objectType(x) == "transform" for x in cmds.listRelatives(descendant, allDescendents=True, fullPath=True) or []):
                cmds.delete(descendant)

        object = target
        cmds.rename(cmds.listRelatives(object, shapes=True, fullPath=True)[0], object.split('|')[-1] + "Shape")

    else:
        if parent:
            cmds.parent(object, parent)
        else:
            cmds.parent(object, world=True)
        cmds.delete(object, constructionHistory=True)
        object = cmds.rename(object, name)

    if skined_meshes:
        # 結合後のメッシュをインフルエンスの和集合でバインドし直してウェイトを復帰する
        # 現在のポーズでバインドされるため、bindPreMatrix を元の skinCluster の値に戻してバインド時の状態にする
        skincluster = cmds.skinCluster(all_influences, object, toSelectedBones=True, maximumInfluences=max_influences, obeyMaxInfluences=False)[0]
        cmds.setAttr(skincluster + ".maxInfluences", max_influences)
        cmds.setAttr(skincluster + ".maintainMaxInfluences", maintain_max_influences)

        dp_object = om.MGlobal.getSelectionListByName(object).getDagPath(0)
        dp_object.extendToShape()
        fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(skincluster).getDependNode(0))
        index_by_name = {dp.partialPathName(): fn_skin.indexForInfluenceObject(dp) for dp in fn_skin.influenceObjects()}
        influence_indices = om.MIntArray([index_by_name[influence] for influence in all_influences])

        # バインドポーズを選んだ場合はその姿勢で新たにバインドしたものとして扱い、元の bindPreMatrix には戻さない
        if not selected_pose:
            for influence in all_influences:
                cmds.setAttr(f"{skincluster}.bindPreMatrix[{index_by_name[influence]}]", bind_pre_matrices[influence], type="matrix")

        fn_comp = om.MFnSingleIndexedComponent()
        all_vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
        fn_comp.setCompleteData(om.MFnMesh(dp_object).numVertices)

        # ウェイトは正規化済みなので、Maya の正規化による誤差の修正を避けるため設定中は正規化を無効にする
        cmds.setAttr(skincluster + ".normalizeWeights", 0)
        fn_skin.setWeights(dp_object, all_vtx_comp, influence_indices, om.MDoubleArray(all_weights), normalize=False)
        cmds.setAttr(skincluster + ".normalizeWeights", 1)

    # バインドで選択が変わるため、結合後のメッシュを選択し直す
    cmds.select(object, replace=True)


def _copy_skin_weights_to_duplicate(source, duplicate):
    """source をバインドしているインフルエンスで複製をバインドし、source のウェイトを頂点番号の対応で API で写す

    Args:
        source (str): skinCluster を持つメッシュ
        duplicate (str): source を複製した、skinCluster を持たないメッシュ。頂点の並びが source と同じであること
    """
    skincluster = cmds.ls(cmds.listHistory(source), type="skinCluster")[0]
    influences = cmds.skinCluster(skincluster, q=True, influence=True)
    max_influence = cmds.skinCluster(skincluster, q=True, maximumInfluences=True)

    # バインドするとインフルエンスが選択されるので、選択を戻す
    selections = cmds.ls(selection=True)
    duplicate_skincluster = cmds.skinCluster(*influences, duplicate, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

    if selections:
        cmds.select(selections, replace=True)

    else:
        cmds.select(clear=True)

    slist = om.MSelectionList()
    slist.add(source)
    slist.add(skincluster)
    slist.add(duplicate)
    slist.add(duplicate_skincluster)
    dp_source = slist.getDagPath(0)
    fn_skin = oma.MFnSkinCluster(slist.getDependNode(1))
    dp_duplicate = slist.getDagPath(2)
    fn_duplicate_skin = oma.MFnSkinCluster(slist.getDependNode(3))

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.setCompleteData(om.MFnMesh(dp_source).numVertices)
    weights, _ = fn_skin.getWeights(dp_source, vtx_comp)

    # 同じジョイントでバインドしているので、フルパスで列を対応付ける
    index_by_path = {dp.fullPathName(): i for i, dp in enumerate(fn_duplicate_skin.influenceObjects())}
    influence_indices = om.MIntArray([index_by_path[dp.fullPathName()] for dp in fn_skin.influenceObjects()])

    # 元のウェイトがそのまま入るよう書き込む間だけ正規化を止める。setWeights は Undo できないので snapshotState で保存する
    normalize_weights = cmds.getAttr(duplicate_skincluster + ".normalizeWeights")
    cmds.setAttr(duplicate_skincluster + ".normalizeWeights", 0)

    with ss.snapshot_state(targets=[duplicate], weight=True):
        fn_duplicate_skin.setWeights(dp_duplicate, vtx_comp, influence_indices, weights, normalize=False)

    cmds.setAttr(duplicate_skincluster + ".normalizeWeights", normalize_weights)


def duplicate_object():
    """選択オブジェクトを複製する。スキンバインド済みの場合はウェイトも複製する。

    選択が Transform または Mesh でない場合は何もしない。
    Transform の場合はその Shape (Mesh) を対象とする。
    """
    selection = cmds.ls(selection=True)

    if selection:
        if cmds.objectType(selection[0]) not in ('transform', 'mesh'):
            return

        for sel in selection:
            obj_type = cmds.objectType(sel)

            if obj_type == 'transform':
                shapes = cmds.listRelatives(sel, shapes=True, type='mesh', fullPath=True) or []
                if not shapes:
                    continue
                object = shapes[0]

            elif obj_type == 'mesh':
                object = sel

            else:
                continue

            # オブジェクト複製
            dup_transform = cmds.duplicate(object)[0]
            shapes2 = cmds.listRelatives(dup_transform, shapes=True) or []
            object2 = shapes2[0] if shapes2 else dup_transform

            # skined ならウェイト複製
            if nu.is_skined(object):
                _copy_skin_weights_to_duplicate(object, object2)


def duplicate_faces(extract=False):
    """選択フェースを別オブジェクトとして複製する。スキンバインド済みの場合はウェイトも複製する。

    選択フェースはメッシュごとにインデックスとして取得し、メッシュごとに 1 つの複製を作成する。

    Args:
        extract (bool, optional): True の場合、複製後に元メッシュから選択フェースを削除する. Defaults to False.
    """
    # 選択コンポーネント取得
    face_indices_per_shape = {}
    it = om.MItSelectionList(om.MGlobal.getActiveSelectionList(), om.MFn.kMeshPolygonComponent)

    while not it.isDone():
        dag_path, component = it.getComponent()
        indices = om.MFnSingleIndexedComponent(component).getElements()
        face_indices_per_shape.setdefault(dag_path.fullPathName(), set()).update(indices)
        it.next()

    if not face_indices_per_shape:
        return None

    for shape, face_indices in face_indices_per_shape.items():
        # オブジェクト複製
        dup_transform = cmds.duplicate(shape)[0]
        shapes2 = cmds.listRelatives(dup_transform, shapes=True, noIntermediate=True, fullPath=True) or []
        shape2 = shapes2[0] if shapes2 else dup_transform

        # skined ならウェイト複製
        if nu.is_skined(shape):
            _copy_skin_weights_to_duplicate(shape, shape2)

        # 選択コンポーネント以外削除
        num_faces = cmds.polyEvaluate(shape2, face=True)
        delete_faces = [f"{shape2}.f[{fi}]" for fi in range(num_faces) if fi not in face_indices]

        if delete_faces:
            cmds.delete(delete_faces)

        # extract True なら元オブジェクトの選択コンポーネント削除
        if extract:
            cmds.delete([f"{shape}.f[{fi}]" for fi in sorted(face_indices)])

        cmds.bakePartialHistory(shape, ppt=True)
        cmds.bakePartialHistory(shape2, ppt=True)


def select_siblings(joint_only=True):
    """選択ノードの兄弟をすべて選択する。選択ノード自身も含む

    親が無いノードは対象にしない。

    Args:
        joint_only (bool, optional): True ならジョイントだけを対象にする。False ならジョイントを含むトランスフォームを対象にする. Defaults to True.
    """
    node_type = "joint" if joint_only else "transform"
    siblings = []

    for node in cmds.ls(selection=True, type=node_type, long=True):
        parent = cmds.listRelatives(node, parent=True, fullPath=True)

        if not parent:
            continue

        candidates = cmds.listRelatives(parent[0], children=True, type=node_type, fullPath=True) or []
        siblings.extend(x for x in candidates if x not in siblings)

    if siblings:
        cmds.select(siblings, replace=True)


def select_children(joint_only=True):
    """選択ノードの直下の子をすべて選択する

    Args:
        joint_only (bool, optional): True ならジョイントだけを対象にする。False ならジョイントを含むトランスフォームを対象にする. Defaults to True.
    """
    node_type = "joint" if joint_only else "transform"
    children = []

    for node in cmds.ls(selection=True, type=node_type, long=True):
        candidates = cmds.listRelatives(node, children=True, type=node_type, fullPath=True) or []
        children.extend(x for x in candidates if x not in children)

    if children:
        cmds.select(children, replace=True)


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


def reduce_joints():
    """選択ジョイントだけを削除し、その子を削除したジョイントの親に付け替える

    子はワールド空間の位置を保つ。親のスケールが不均一な場合、ジョイントはシアーを持てないので回転とスケールはずれる。
    """
    joints = cmds.ls(selection=True, type="joint", long=True)

    if not joints:
        return

    # 付け替えでフルパスが変わるので UUID で引く。子を持つ側から消えないよう深い順に処理する
    joints.sort(key=lambda x: x.count("|"), reverse=True)
    joint_uuids = cmds.ls(joints, uuid=True)
    reparented_uuids = []

    cmds.undoInfo(openChunk=True)

    try:
        for joint_uuid in joint_uuids:
            joint = cmds.ls(joint_uuid, long=True)[0]
            parent = cmds.listRelatives(joint, parent=True, fullPath=True)
            children = cmds.listRelatives(joint, children=True, type="transform", fullPath=True) or []

            # 子のスケールが変わると segmentScaleCompensate を通して孫以下も動くので、子孫すべてのワールド行列を浅い順に記録する
            descendants = cmds.listRelatives(joint, allDescendents=True, type="transform", fullPath=True) or []
            descendants.sort(key=lambda x: x.count("|"))
            descendant_matrices = [(cmds.ls(x, uuid=True)[0], om.MMatrix(cmds.xform(x, query=True, matrix=True, worldSpace=True))) for x in descendants]

            # 普通に parent するとワールド位置を保つためのトランスフォームが挿入されることがあるので、相対で付け替えてからワールド行列を戻す
            for child in children:
                child_uuid = cmds.ls(child, uuid=True)[0]

                if parent:
                    cmds.parent(child, parent[0], relative=True)

                else:
                    cmds.parent(child, world=True, relative=True)

                reparented_uuids.append(child_uuid)

            for node_uuid, matrix in descendant_matrices:
                node = cmds.ls(node_uuid, long=True)[0]

                if not om.MMatrix(cmds.xform(node, query=True, matrix=True, worldSpace=True)).isEquivalent(matrix, 1e-6):
                    _set_world_matrix(node, list(matrix))

            cmds.delete(cmds.ls(joint_uuid, long=True)[0])

        # 付け替えた子が選択ジョイントでもあった場合は、後で削除されて残っていない
        remaining = cmds.ls(reparented_uuids, long=True)

        if remaining:
            cmds.select(remaining, replace=True)

        else:
            cmds.select(clear=True)

    finally:
        cmds.undoInfo(closeChunk=True)


class NN_ToolWindow(object):

    def __init__(self):
        self.window = window_name
        self.title = window_name
        self.size = (10, 10)
        self.transform_options = ui.TransformOptions("NN_Mirror")

    def create(self):
        if cmds.window(self.window, exists=True):
            cmds.deleteUI(self.window, window=True)

        cmds.window(
            self.window,
            t=self.title,
            maximizeButton=False,
            minimizeButton=False,
            widthHeight=self.size,
            sizeable=False,
            resizeToFitChildren=True
            )

        self.layout()
        cmds.showWindow(self.window)

        # 閉じたウィンドウのボタンではモードを解除できなくなるので、ウィンドウと一緒にモードも止める
        cmds.scriptJob(uiDeleted=[self.window, pin_children.stop], runOnce=True)

    def layout(self):
        separator_width = 250

        with ui.column_layout():
            with ui.row_layout():
                ui.button(label='Geo', width=ui.width(2), c=self.onMirrorFaceOp)
                ui.button(label='X+', c=self.onMirrorFaceXPosi, dgc=self.onCutGeoXPosi, bgc=ui.color_x, annotation="L: Mirror\nM: Cut\nCtrl + L: 片面削除")
                ui.button(label='X-', c=self.onMirrorFaceXNega, dgc=self.onCutGeoXNega, bgc=ui.color_x, annotation="L: Mirror\nM: Cut\nCtrl + L: 片面削除")
                ui.button(label='Y+', c=self.onMirrorFaceYPosi, dgc=self.onCutGeoYPosi, bgc=ui.color_y, annotation="L: Mirror\nM: Cut\nCtrl + L: 片面削除")
                ui.button(label='Y-', c=self.onMirrorFaceYNega, dgc=self.onCutGeoYNega, bgc=ui.color_y, annotation="L: Mirror\nM: Cut\nCtrl + L: 片面削除")
                ui.button(label='Z+', c=self.onMirrorFaceZPosi, dgc=self.onCutGeoZPosi, bgc=ui.color_z, annotation="L: Mirror\nM: Cut\nCtrl + L: 片面削除")
                ui.button(label='Z-', c=self.onMirrorFaceZNega, dgc=self.onCutGeoZNega, bgc=ui.color_z, annotation="L: Mirror\nM: Cut\nCtrl + L: 片面削除")
                self.eb_center_threshold = ui.eb_float(v=0.001, width=ui.width2)

            with ui.row_layout():
                ui.header(label='Set')
                ui.button(label='X = ', c=self.onSetXOS, dgc=self.onSetXWS, bgc=ui.color_x, width=ui.width1, annotation="L: Object\nM: World\nShift: Negative")
                ui.button(label='Y = ', c=self.onSetYOS, dgc=self.onSetYWS, bgc=ui.color_y, width=ui.width1, annotation="L: Object\nM: World\nShift: Negative")
                ui.button(label='Z = ', c=self.onSetZOS, dgc=self.onSetZWS, bgc=ui.color_z, width=ui.width1, annotation="L: Object\nM: World\nShift: Negative")
                self.coord_value = ui.eb_float(v=0, width=ui.width2)
                self.cb_set_position_relative = ui.check_box(label="Relative", v=False)

            with ui.row_layout():
                ui.header(label='Flip')
                ui.button(label='Flip X', c=self.onFlipX, bgc=ui.color_x, width=ui.width2)
                ui.button(label='Flip Y', c=self.onFlipY, bgc=ui.color_y, width=ui.width2)
                ui.button(label='Flip Z', c=self.onFlipZ, bgc=ui.color_z, width=ui.width2)

            with ui.row_layout():
                ui.header(label='Flatten')
                ui.button(label='Flatten X', c=self.onFlattenX, bgc=ui.color_x, width=ui.width2)
                ui.button(label='Flatten Y', c=self.onFlattenY, bgc=ui.color_y, width=ui.width2)
                ui.button(label='Flatten Z', c=self.onFlattenZ, bgc=ui.color_z, width=ui.width2)

            with ui.row_layout():
                ui.header(label='Constraint')
                self.transform_options.constraint_check_box("surface", label="Surface", width=ui.width(2.5), height=ui.height(1))
                self.transform_options.constraint_check_box("edge", label="Edge", width=ui.width(2), height=ui.height(1))
                self.transform_options.preserve_uv_check_box(width=ui.width(3.5), height=ui.height(1))

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.button(label='Weight', width=ui.width(2), c=self.onMirrorWeightOp)
                ui.button(label='X+', c=self.onMirrorWeightXPosi, bgc=ui.color_x)
                ui.button(label='X-', c=self.onMirrorWeightXNega, bgc=ui.color_x)
                ui.button(label='Y+', c=self.onMirrorWeightYPosi, bgc=ui.color_y)
                ui.button(label='Y-', c=self.onMirrorWeightYNega, bgc=ui.color_y)
                ui.button(label='Z+', c=self.onMirrorWeightZPosi, bgc=ui.color_z)
                ui.button(label='Z-', c=self.onMirrorWeightZNega, bgc=ui.color_z)
                self.cb_label_mirror = ui.check_box(label="Label", v=True)

            with ui.row_layout():
                ui.header(label='')
                ui.button(label='Label Editor', c=self.onLabelEditor)
                ui.button(label='copyWeightOp', c=self.onCopyWeightOp)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.button(label='Joint', width=ui.width(2), c=self.onMirrorJointOp)
                ui.button(label='X', c=self.onMirrorJointX, dgc=self.onMirrorJointXWorld, bgc=ui.color_x, width=ui.width2, annotation="L: Object (with parent)\nM: World")
                ui.button(label='Y', c=self.onMirrorJointY, dgc=self.onMirrorJointYWorld, bgc=ui.color_y, width=ui.width2, annotation="L: Object (with parent)\nM: World")
                ui.button(label='Z', c=self.onMirrorJointZ, dgc=self.onMirrorJointZWorld, bgc=ui.color_z, width=ui.width2, annotation="L: Object (with parent)\nM: World")
                ui.button(label='Symm', c=self.onSymmetrizeJointOriPos, width=ui.width(2), annotation="")

            with ui.row_layout():
                ui.button(label='JointTool', c=self.onJointTool, bgc=ui.color_joint, width=ui.width2)
                self.eb_prefix_from = ui.eb_text(text="L_")
                self.eb_prefix_to = ui.eb_text(text="R_")

            with ui.row_layout():
                ui.header(label='')
                ui.button(label='SetRadius', c=self.onSetRadius, width=ui.width2)
                ui.button(label="Add Inf", c=self.onAddInfluence, width=ui.width(2))
                ui.button(label="Reduce Joint", c=self.onReduceJoints, width=ui.width(2.6))

            with ui.row_layout():
                ui.button(label="Orient", c=self.onOrientJointOp, width=ui.width(2))
                ui.button(label="Radial", c=self.onOrientRadial, width=ui.width(2))
                ui.button(label="PreserveY", c=self.onOrientPreserveY, dgc=self.onOrientPreserveZ, width=ui.width(2), annotation="L: Preserve Y \nM: Preserve Z")
                ui.button(label="Equalize", c=self.onJointEqualize, width=ui.width(2))
                self.bt_pin_children = ui.button(label="PinChild", c=self.onPinChildren, width=ui.width(2), annotation="選択ジョイントの子を今の位置に固定したまま TRS / jointOrient を編集する\nもう一度押すと解除")

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='Select')
                ui.button(label="Children", c=self.onSelectChildJoints, dgc=self.onSelectChildObjects, width=ui.width(2), annotation="LMB: ジョイントのみ\nMMB: 全オブジェクト")
                ui.button(label="Siblings", c=self.onSelectSiblingJoints, dgc=self.onSelectSiblingObjects, width=ui.width(2), annotation="LMB: ジョイントのみ\nMMB: 全オブジェクト")

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='weight')
                ui.button(label='export', c=self.onExportWeight, dgc=self.onExportWeightOptions)
                self.cb_specify_name = ui.check_box(label='specify name', v=False)
                self.eb_tempname = ui.eb_text(text="temp", width=ui.width(3))

            with ui.row_layout():
                ui.header(label='')
                ui.button(label='index', c=self.onImportWeightIndex, dgc=self.onImportWeightIndexB, annotation="L: ReBind\nM: Keep Bind\nShift+Lクリック: 読み替えインポート")
                ui.button(label='nearest', c=self.onImportWeightNearest, dgc=self.onImportWeightNearestB, annotation="L: ReBind\nM: Keep Bind\nShift+Lクリック: 読み替えインポート")
                # ui.button(label='barycentric', c=self.onImportWeightBarycentric, dgc=self.onImportWeightOptions, annotation="L: ReBind\nM: Keep Bind")
                ui.button(label='bilinear', c=self.onImportWeightBilinear, dgc=self.onImportWeightBilinearB, annotation="L: ReBind\nM: Keep Bind\nShift+Lクリック: 読み替えインポート")
                ui.button(label='over', c=self.onImportWeightOver, dgc=self.onImportWeightOverB, annotation="L: ReBind\nM: Keep Bind\nShift+Lクリック: 読み替えインポート")

            with ui.row_layout():
                ui.header(label='')
                ui.button(label='Fast Export', c=self.onFastExportWeight)
                ui.button(label='Fast Import', c=self.onFastImportWeight, annotation="Shift+Lクリック: 読み替えインポート")

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='bind')
                ui.button(label='bind Op', c=self.onBindOptions, dgc=self.onBind, annotation="L: Bind Options\nM: Auto")
                ui.button(label='unbind', c=self.onUnbind, dgc=self.onUnbindOptions, annotation="L: Unbind\nM: Options")

            with ui.row_layout():
                ui.header(label='')
                ui.button(label='reset pose', c=self.onResetPose)
                ui.button(label='move joint', c=self.onMoveSkinedJointTool)
                ui.button(label='del pose', c=self.onDeletePose)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='combine')
                ui.button(label='combine', c=self.onCombine)
                ui.button(label='combine Op', c=self.onCombineOptions)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='Anim')
                ui.button(label='export', c=self.onExportAnim)
                ui.button(label='import', c=self.onImportAnim)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='Editor')
                ui.button(label='SIWE', c=self.onEditorSIWE)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='AriTools')
                ui.button(label='Symm', c=self.onAriSymmetryChecker)
                ui.button(label='Circle', c=self.onAriCircleVertex)
                ui.button(label='SelectEdge', c=self.onAriSelectEdgeLoopRing)

            with ui.row_layout():
                ui.header(label='')
                ui.button(label='SplitPolygon', c=self.onAriSplitPolygon)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='Mesh')
                ui.button(label='Extract', c=self.onExtract)
                ui.button(label='Duplicate', c=self.onDuplicate)
                ui.button(label='QRemesher', c=self.onQuadRemesher)

            ui.separator(width=separator_width)

            with ui.row_layout():
                ui.header(label='Etc')
                ui.button(label='Get Pos', c=self.onGetPos, annotation=u"Shift + L: World")
                ui.button(label='Set Pos', c=self.onSetPos, annotation=u"Shift + L: World")
                ui.button(label="GoZ", c=self.onGoZ)

    def onMirrorFaceXPosi(self, *args):
        if ui.is_ctrl():
            cut_half(axis=0, delete_positive=True)

            return

        center_threshold = ui.get_value(self.eb_center_threshold)
        mirror_objects(axis=0, direction=0, cut=False, center_tolerance=center_threshold)

    def onMirrorFaceXNega(self, *args):
        if ui.is_ctrl():
            cut_half(axis=0, delete_positive=False)

            return

        center_threshold = ui.get_value(self.eb_center_threshold)
        mirror_objects(axis=0, direction=1, cut=False, center_tolerance=center_threshold)

    def onMirrorFaceYPosi(self, *args):
        if ui.is_ctrl():
            cut_half(axis=1, delete_positive=True)

            return

        center_threshold = ui.get_value(self.eb_center_threshold)
        mirror_objects(axis=1, direction=0, cut=False, center_tolerance=center_threshold)

    def onMirrorFaceYNega(self, *args):
        if ui.is_ctrl():
            cut_half(axis=1, delete_positive=False)

            return

        center_threshold = ui.get_value(self.eb_center_threshold)
        mirror_objects(axis=1, direction=1, cut=False, center_tolerance=center_threshold)

    def onMirrorFaceZPosi(self, *args):
        if ui.is_ctrl():
            cut_half(axis=2, delete_positive=True)

            return

        center_threshold = ui.get_value(self.eb_center_threshold)
        mirror_objects(axis=2, direction=0, cut=False, center_tolerance=center_threshold)

    def onMirrorFaceZNega(self, *args):
        if ui.is_ctrl():
            cut_half(axis=2, delete_positive=False)

            return

        center_threshold = ui.get_value(self.eb_center_threshold)
        mirror_objects(axis=2, direction=1, cut=False, center_tolerance=center_threshold)

    def onMirrorFaceOp(self, *args):
        mel.eval('MirrorPolygonGeometryOptions')

    def onSetXOS(self, *args):
        v = ui.get_value(self.coord_value)
        if ui.is_shift():
            v *= -1

        relative = ui.get_value(self.cb_set_position_relative)
        nm.set_coord('x', v, space="object", relative=relative, constraint=self.transform_options.constraint, preserve_uv=self.transform_options.preserve_uv)

    def onSetYOS(self, *args):
        v = ui.get_value(self.coord_value)
        if ui.is_shift():
            v *= -1

        relative = ui.get_value(self.cb_set_position_relative)
        nm.set_coord('y', v, space="object", relative=relative, constraint=self.transform_options.constraint, preserve_uv=self.transform_options.preserve_uv)

    def onSetZOS(self, *args):
        v = ui.get_value(self.coord_value)
        if ui.is_shift():
            v *= -1

        relative = ui.get_value(self.cb_set_position_relative)
        nm.set_coord('z', v, space="object", relative=relative, constraint=self.transform_options.constraint, preserve_uv=self.transform_options.preserve_uv)

    def onSetXWS(self, *args):
        v = ui.get_value(self.coord_value)
        if ui.is_shift():
            v *= -1

        relative = ui.get_value(self.cb_set_position_relative)
        nm.set_coord('x', v, space="world", relative=relative, constraint=self.transform_options.constraint, preserve_uv=self.transform_options.preserve_uv)

    def onSetYWS(self, *args):
        v = ui.get_value(self.coord_value)
        if ui.is_shift():
            v *= -1

        relative = ui.get_value(self.cb_set_position_relative)
        nm.set_coord('y', v, space="world", relative=relative, constraint=self.transform_options.constraint, preserve_uv=self.transform_options.preserve_uv)

    def onSetZWS(self, *args):
        v = ui.get_value(self.coord_value)
        if ui.is_shift():
            v *= -1

        relative = ui.get_value(self.cb_set_position_relative)
        nm.set_coord('z', v, space="world", relative=relative, constraint=self.transform_options.constraint, preserve_uv=self.transform_options.preserve_uv)

    def onSetZeroCenter(objects, axis):
        """
        指定オブジェクトの頂点のうちシンメトリ面に近い頂点の座標を厳密に0に設定する
        """
        selection = cmds.ls(selection=True, flatten=True)
        for v in selection:
            x, y, z = cmds.xform(v, q=True, a=True, os=True, t=True)
            cmds.xform(v, a=True, os=True, t=(0, y, z))

    def onCutGeoXPosi(self, *args):
        mirror_objects(axis=0, direction=0, cut=True)

    def onCutGeoXNega(self, *args):
        mirror_objects(axis=0, direction=1, cut=True)

    def onCutGeoYPosi(self, *args):
        mirror_objects(axis=1, direction=0, cut=True)

    def onCutGeoYNega(self, *args):
        mirror_objects(axis=1, direction=1, cut=True)

    def onCutGeoZPosi(self, *args):
        mirror_objects(axis=2, direction=0, cut=True)

    def onCutGeoZNega(self, *args):
        mirror_objects(axis=2, direction=1, cut=True)

    def onFlipX(self, *args):
        selections = cmds.ls(selection=True, flatten=True)
        vts = cmds.filterExpand(cmds.polyListComponentConversion(selections, tv=True), sm=31)
        for vtx in vts:
            p = cmds.xform(vtx, q=True, os=True, t=True)
            new_point = [-p[0], p[1], p[2]]
            cmds.xform(vtx, os=True, t=new_point)
        cmds.polyNormal(normalMode=0, userNormalMode=0, ch=1)

    def onFlipY(self, *args):
        selections = cmds.ls(selection=True, flatten=True)
        vts = cmds.filterExpand(cmds.polyListComponentConversion(selections, tv=True), sm=31)
        for vtx in vts:
            p = cmds.xform(vtx, q=True, os=True, t=True)
            new_point = [p[0], -p[1], p[2]]
            cmds.xform(vtx, os=True, t=new_point)
        cmds.polyNormal(normalMode=0, userNormalMode=0, ch=1)

    def onFlipZ(self, *args):
        selections = cmds.ls(selection=True, flatten=True)
        vts = cmds.filterExpand(cmds.polyListComponentConversion(selections, tv=True), sm=31)
        for vtx in vts:
            p = cmds.xform(vtx, q=True, os=True, t=True)
            new_point = [p[0], p[1], -p[2]]
            cmds.xform(vtx, os=True, t=new_point)
        cmds.polyNormal(normalMode=0, userNormalMode=0, ch=1)

    def _flatten(self, axis):
        """選択中のエッジを軸方向に潰す。拘束が選ばれていなければ Edge で潰す

        Args:
            axis (str): 潰す軸。"x", "y", "z" のいずれか
        """
        constraint = self.transform_options.constraint
        if constraint == "none":
            constraint = "edge"

        nm.align_horizontally(each_polyline=True, axis=axis, constraint=constraint, preserve_uv=self.transform_options.preserve_uv)

    def onFlattenX(self, *args):
        self._flatten("x")

    def onFlattenY(self, *args):
        self._flatten("y")

    def onFlattenZ(self, *args):
        self._flatten("z")

    def onMirrorWeightXPosi(self, *args):
        method = "label" if ui.get_value(self.cb_label_mirror) else "closestJoint"

        if method == "label" and not confirm_label_mirror():
            return

        cmds.copySkinWeights(mirrorMode="YZ", mirrorInverse=True,surfaceAssociation="closestPoint", influenceAssociation=method)

    def onMirrorWeightXNega(self, *args):
        method = "label" if ui.get_value(self.cb_label_mirror) else "closestJoint"

        if method == "label" and not confirm_label_mirror():
            return

        cmds.copySkinWeights(mirrorMode="YZ", surfaceAssociation="closestPoint", influenceAssociation=method)

    def onMirrorWeightYPosi(self, *args):
        method = "label" if ui.get_value(self.cb_label_mirror) else "closestJoint"

        if method == "label" and not confirm_label_mirror():
            return

        cmds.copySkinWeights(mirrorMode="XZ", mirrorInverse=True,surfaceAssociation="closestPoint", influenceAssociation=method)

    def onMirrorWeightYNega(self, *args):
        method = "label" if ui.get_value(self.cb_label_mirror) else "closestJoint"

        if method == "label" and not confirm_label_mirror():
            return

        cmds.copySkinWeights(mirrorMode="XZ", surfaceAssociation="closestPoint", influenceAssociation=method)

    def onMirrorWeightZPosi(self, *args):
        method = "label" if ui.get_value(self.cb_label_mirror) else "closestJoint"

        if method == "label" and not confirm_label_mirror():
            return

        cmds.copySkinWeights(mirrorMode="XY", mirrorInverse=True,surfaceAssociation="closestPoint", influenceAssociation=method)

    def onMirrorWeightZNega(self, *args):
        method = "label" if ui.get_value(self.cb_label_mirror) else "closestJoint"

        if method == "label" and not confirm_label_mirror():
            return

        cmds.copySkinWeights(mirrorMode="XY", surfaceAssociation="closestPoint", influenceAssociation=method)

    def onMirrorWeightOp(self, *args):
        mel.eval('MirrorSkinWeightsOptions')

    def onMirrorJointX(self, *args):
        self._mirrorJoint(axis="x")

    def onMirrorJointY(self, *args):
        self._mirrorJoint(axis="y")

    def onMirrorJointZ(self, *args):
        self._mirrorJoint(axis="z")

    def _mirrorJoint(self, axis="x", *args):
        if axis == "x":
            mirror_dir = "mirrorYZ"
        elif axis == "y":
            mirror_dir = "mirrorXZ"
        elif axis == "z":
            mirror_dir = "mirrorXY"
        else:
            raise("unkown axis")

        current_selections = cmds.ls(selection=True)

        joints = cmds.ls(selection=True, type="joint")

        cmds.select(clear=True)
        root_joint = cmds.joint(p=[0, 0, 0])

        for joint in joints:
            cmds.select(joint, replace=True)
            prefix_from = ui.get_value(self.eb_prefix_from)
            prefix_to = ui.get_value(self.eb_prefix_to)
            mel.eval('mirrorJoint -%s -mirrorBehavior -searchReplace "%s" "%s";' % (mirror_dir, prefix_from, prefix_to))

        cmds.select(current_selections)

    def onMirrorJointXWorld(self, *args):
        self._mirrorJointWorld(axis="x")

    def onMirrorJointYWorld(self, *args):
        self._mirrorJointWorld(axis="y")

    def onMirrorJointZWorld(self, *args):
        self._mirrorJointWorld(axis="z")

    def _mirrorJointWorld(self, axis="x", *args):
        if axis == "x":
            mirror_dir = "mirrorYZ"
        elif axis == "y":
            mirror_dir = "mirrorXZ"
        elif axis == "z":
            mirror_dir = "mirrorXY"
        else:
            raise("unkown axis")

        current_selections = cmds.ls(selection=True)

        joints = cmds.ls(selection=True, type="joint")

        cmds.select(clear=True)
        root_joint = cmds.joint(p=[0, 0, 0])

        for joint in joints:
            current_parent = cmds.listRelatives(joint, parent=True, fullPath=True)
            cmds.parent(joint, root_joint)
            prefix_from = ui.get_value(self.eb_prefix_from)
            prefix_to = ui.get_value(self.eb_prefix_to)
            cmds.select(joint, replace=True)
            opposite_joint = cmds.mirrorJoint(joint, mirrorBehavior=True, searchReplace=(prefix_from, prefix_to), **{mirror_dir: True})[0]
            print(opposite_joint)
            cmds.parent(opposite_joint, world=True)
            if current_parent:
                cmds.parent(joint, current_parent[0])
            else:
                cmds.parent(joint, world=True)

        cmds.delete(root_joint)
        cmds.select(current_selections)

    def onMirrorJointOp(self, *args):
        mel.eval('MirrorJointOptions')

    def _get_opposite_joint(self, joint_name):    
        prefix_from = ui.get_value(self.eb_prefix_from)
        prefix_to = ui.get_value(self.eb_prefix_to)

        basename = joint_name.split("|")[-1]
        
        if re.search(prefix_from, basename):
            return re.sub(prefix_from, prefix_to, basename)
        
        if re.search(prefix_to, basename):
            return re.sub(prefix_to, prefix_from, basename)
        
        return None

    def _mirror_joint(self, joint, pos=True, ori=True):
        opposite_joint = self._get_opposite_joint(joint)
        if not opposite_joint or not cmds.objExists(opposite_joint):
            print(f"{joint}に対応するジョイントが見つかりませんでした。")
            return
        
        # ジョイントのワールドマトリクス
        matrix = cmds.xform(joint, query=True, matrix=True, worldSpace=True)

        # 対向ジョイントのワールドマトリクス
        opposite_matrix = cmds.xform(opposite_joint, query=True, matrix=True, worldSpace=True)

        # 対向ジョイントの基底ベクトルと位置を取得
        obx = om.MVector(opposite_matrix[0:3])
        oby = om.MVector(opposite_matrix[4:7])
        obz = om.MVector(opposite_matrix[8:11])
        op = om.MVector(opposite_matrix[12:15])

        # 新しい基底ベクトルと位置を計算
        new_bx = om.MVector(-obx.x, obx.y, obx.z)
        new_by = om.MVector(-oby.x, oby.y, oby.z)
        new_bz = new_bx ^ new_by
        new_p = om.MVector(-op.x, op.y, op.z)

        # 新しいマトリックスを作成
        new_matrix = matrix
        
        if pos:
            new_matrix[12:15] = [new_p.x, new_p.y, new_p.z]

        if ori:
            new_matrix[0:3] = [new_bx.x, new_bx.y, new_bx.z]
            new_matrix[4:7] = [new_by.x, new_by.y, new_by.z]
            new_matrix[8:11] = [new_bz.x, new_bz.y, new_bz.z]

        # 子があればワールドマトリックスを取得
        children = cmds.listRelatives(joint, children=True, fullPath=True) or []
        child_matrices = [cmds.xform(child, query=True, matrix=True, worldSpace=True) for child in children]

        # 新しいマトリクスを適用
        cmds.xform(joint, matrix=new_matrix, worldSpace=True)

        # 回転をフリーズ
        cmds.makeIdentity(joint, apply=True, rotate=True)

        # 子を復帰
        for child, child_matrix in zip(children, child_matrices):
            cmds.xform(child, matrix=child_matrix, worldSpace=True)
            cmds.makeIdentity(child, apply=True, rotate=True)

    def onSymmetrizeJointOriPos(self, *args):
        # 選択されたジョイントを取得
        selected_joints = cmds.ls(selection=True, type='joint', long=True)
        if not selected_joints:
            cmds.error("ジョイントを選択してください。")
            return

        # 階層が浅い順にソート
        selected_joints.sort(key=lambda x: x.count('|'))

        # ジョイントの対象化
        for joint in selected_joints:
            self._mirror_joint(joint)

    def onOrientJointOp(self, *args):
        mel.eval('OrientJointOptions')

    def onOrientRadial(self, *args):
        """ジョイントを親に対して放射状にやるように方向付けする"""
        for joint in cmds.ls(selection=True, type="joint", long=True):
            parent = (cmds.listRelatives(joint, parent=True, fullPath=True) or [None])[0]
            child = (cmds.listRelatives(joint, children=True, fullPath=True) or [None])[0]

            if not parent:
                continue

            if not child:
                cmds.xform(joint, rotation=(0, 0, 0))
                cmds.setAttr(f"{joint}.jointOrientX", 0)
                cmds.setAttr(f"{joint}.jointOrientY", 0)
                cmds.setAttr(f"{joint}.jointOrientZ", 0)
                continue

            # この復帰用に子の姿勢を保存
            children = cmds.listRelatives(joint, children=True, fullPath=True)
            children_matrix = dict()
            for c in children:
                children_matrix[c] = cmds.xform(c, q=True, matrix=True, worldSpace=True)

            joint_matrix = cmds.xform(joint, q=True, matrix=True, worldSpace=True)
            parent_matrix = cmds.xform(parent, q=True, matrix=True, worldSpace=True)
            child_matrix = cmds.xform(child, q=True, matrix=True, worldSpace=True)

            joint_pos = om.MVector(joint_matrix[12:15])
            parent_pos = om.MVector(parent_matrix[12:15])
            child_pos = om.MVector(child_matrix[12:15])

            parent_dir = (joint_pos - parent_pos).normal()
            child_dir = (child_pos - joint_pos).normal()
            parent_dir

            # 基底ベクトルの計算
            x_basis = child_dir
            z_basis = x_basis ^ parent_dir
            y_basis = -x_basis ^ z_basis

            # 3ジョイントが直線上になっているときは親のYZ軸を使用する
            if abs(parent_dir * child_dir) > 0.99:
                y_basis = om.MVector(parent_matrix[4:7])
                z_basis = om.MVector(parent_matrix[8:11])

            x_basis.normalize()
            y_basis.normalize()
            z_basis.normalize()

            new_matrix = joint_matrix
            new_matrix[0:3] = list(x_basis)
            new_matrix[4:7] = list(y_basis)
            new_matrix[8:11] = list(z_basis)

            # ジョイントの姿勢を変更
            cmds.xform(joint, m=new_matrix, worldSpace=True)

            # 子の復帰
            for child in children:
                cmds.xform(child, m=children_matrix[child], worldSpace=True)

            # 回転のフリーズ
            cmds.makeIdentity(joint, apply=True, rotate=True)

    def onOrientPreserveY(self, *args):
        """Y軸を維持してX軸を子に向ける"""
        from . import orient_joint_preserve_secondary as ojps
        ojps.orient_joint_preserve_secondary(primary="x", secondary="y", zero_leaf_orient=True)

    def onOrientPreserveZ(self, *args):
        """Z軸を維持してX軸を子に向ける"""
        from . import orient_joint_preserve_secondary as ojps
        ojps.orient_joint_preserve_secondary(primary="x", secondary="z", zero_leaf_orient=True)

    def onPinChildren(self, *args):
        """子を固定するモードを切り替える"""
        if pin_children.is_active():
            pin_children.stop()

        else:
            pin_children.start(on_stop=self._update_pin_children_button)
            self._update_pin_children_button()

    def _update_pin_children_button(self):
        """子を固定するモードの状態をボタンのラベルと色に反映する"""
        if not cmds.button(self.bt_pin_children, exists=True):
            return

        if pin_children.is_active():
            cmds.button(self.bt_pin_children, e=True, label="Pinning", backgroundColor=color_pinning)

        else:
            cmds.button(self.bt_pin_children, e=True, label="PinChild", backgroundColor=ui.color_default)

    def onJointEqualize(self, *args):
        """ジョイントの長さを均等にする"""
        for selected_joint in cmds.ls(selection=True, type="joint"):
            joints = cmds.listRelatives(selected_joint, ad=True, fullPath=True)
            total_len = sum([cmds.getAttr(x + ".tx") for x in joints])
            each_len = total_len / len(joints)

            for joint in joints:
                cmds.setAttr(joint + ".tx", each_len)

    def onJointTool(self, *args):
        mel.eval('JointTool')

    def onSetRadius(self, *args):
        nm.set_radius_auto()

    def onSelectSiblingJoints(self, *args):
        """選択ジョイントの兄弟ジョイントをすべて選択する"""
        select_siblings(joint_only=True)

    def onSelectSiblingObjects(self, *args):
        """選択トランスフォームの兄弟のトランスフォームをすべて選択する"""
        select_siblings(joint_only=False)

    def onSelectChildJoints(self, *args):
        """選択ジョイントの直下の子ジョイントをすべて選択する"""
        select_children(joint_only=True)

    def onSelectChildObjects(self, *args):
        """選択トランスフォームの直下の子のトランスフォームをすべて選択する"""
        select_children(joint_only=False)

    def onReduceJoints(self, *args):
        """選択ジョイントだけを削除し、その子を親に付け替える"""
        reduce_joints()

    def onAddInfluence(self, *args):
        """"選択された全てのジョイントを選択された全てのメッシュのスキンクラスターにインフルエンスとして追加する｡"""
        joints = cmds.ls(selection=True, exactType="joint")
        transforms = cmds.ls(selection=True, exactType="transform", long=True)
        target_skinclusters = []

        if not joints or not transforms:
            return

        for transform in transforms:
            all_meshes = cmds.listRelatives(transform, shapes=True, noIntermediate=False, type="mesh", fullPath=True) or []

            for mesh in all_meshes:
                skinclusters = cmds.listConnections(mesh, source=True, type="skinCluster") or []
                target_skinclusters.extend(skinclusters)

        for skincluster in target_skinclusters:
            current_influences = cmds.skinCluster(skincluster, q=True, influence=True)
            additional_influences = list(set(joints) - set(current_influences))
            cmds.skinCluster(skincluster, e=True, addInfluence=additional_influences, weight=0)

            print("added joints to ", skincluster, additional_influences)

    def onExportWeight(self, *args):
        is_specify_name = ui.get_value(self.cb_specify_name)
        filename = ui.get_value(self.eb_tempname)

        if is_specify_name:
            export_weight(specified_name=filename)
        else:
            export_weight()

    def onExportWeightOptions(self, *args):
        mel.eval('ExportDeformerWeights')

    def import_weight(self, method, unbind, remap=False):
        is_specify_name = ui.get_value(self.cb_specify_name)
        filename = ui.get_value(self.eb_tempname)

        if is_specify_name:
            import_weight(specified_name=filename, method=method, unbind=unbind, remap=remap)
        else:
            import_weight(method=method, unbind=unbind, remap=remap)

    def onImportWeightIndex(self, *args):
        self.import_weight(method=BM_INDEX, unbind=True, remap=ui.is_shift())

    def onImportWeightNearest(self, *args):
        self.import_weight(method=BM_NEAREST, unbind=True, remap=ui.is_shift())

    def onImportWeightBarycentric(self, *args):
        self.import_weight(method=BM_BARYCENTRIC, unbind=True)

    def onImportWeightBilinear(self, *args):
        self.import_weight(method=BM_BILINEAR, unbind=True, remap=ui.is_shift())

    def onImportWeightOver(self, *args):
        self.import_weight(method=BM_OVER, unbind=False, remap=ui.is_shift())

    def onImportWeightIndexB(self, *args):
        self.import_weight(method=BM_INDEX, unbind=False)

    def onImportWeightNearestB(self, *args):
        self.import_weight(method=BM_NEAREST, unbind=False)

    def onImportWeightBarycentricB(self, *args):
        self.import_weight(method=BM_BARYCENTRIC, unbind=False)

    def onImportWeightBilinearB(self, *args):
        self.import_weight(method=BM_BILINEAR, unbind=False)

    def onImportWeightOverB(self, *args):
        self.import_weight(method=BM_OVER, unbind=False)

    def onImportWeightOptions(self, *args):
        mel.eval('ImportDeformerWeights')

    def onFastExportWeight(self, *args):
        is_specify_name = ui.get_value(self.cb_specify_name)
        filename = ui.get_value(self.eb_tempname)

        if is_specify_name:
            fast_export_weight(specified_name=filename)
        else:
            fast_export_weight()

    def onFastImportWeight(self, *args):
        is_specify_name = ui.get_value(self.cb_specify_name)
        filename = ui.get_value(self.eb_tempname)

        if is_specify_name:
            fast_import_weight(specified_name=filename, remap=ui.is_shift())
        else:
            fast_import_weight(remap=ui.is_shift())

    def onBindOptions(self, *args):
        mel.eval('SmoothBindSkinOptions')

    def onBind(self, *args):
        cmds.skinCluster()

    def onUnbind(self, *args):
        mel.eval('DetachSkin')

    def onUnbindOptions(self, *args):
        mel.eval('DetachSkinOptions')

    def onResetPose(self, *args):
        """バインドポーズに保存されたTRSのうち、現在選択中のジョイントとその子孫のみ現在の TRS でバインドポーズを上書きする"""
        selected_joints = cmds.ls(selection=True, type="joint") or []

        if selected_joints:
            child_joints = [(cmds.listRelatives(x, children=True, type="joint", fullPath=True) or [None])[0] for x in selected_joints]

        selected_joints = list(filter(None, selected_joints))
        child_joints = list(filter(None, child_joints))
        target_joints = selected_joints + child_joints

        cmds.dagPose(target_joints, reset=True, n="bindPose1", bindPose=True)

    def onMoveSkinedJointTool(self, *args):
        mel.eval("MoveSkinJointsTool")
        cmds.manipMoveContext("moveSkinJointsToolCtx", e=True, orientJointEnabled=True)

    def onDeletePose(self, *args):
        poses = [x for x in cmds.ls(type="dagPose") if "bindPose" in x]

        if len(poses) == 0:
            return

        elif len(poses) >= 2:
            cmds.delete(poses[1:-1])

        else:
            pass

        cmds.rename(poses[0], "bindPose1")

    def onCombine(self, *args):
        """選択メッシュをウェイトを維持して結合する

        直下にシェイプを持たないトランスフォーム (グループ) は、確認したうえでその子孫のメッシュをすべて選択したものとして扱う。
        グループを 1 つだけ選択していた場合は、結合後のオブジェクトをそのグループと同じ名前・親・TRS にする。
        """
        selection = cmds.ls(selection=True, long=True, flatten=True)
        objects = []
        groups = []

        for obj in selection:
            if cmds.objectType(obj) == "transform" and not cmds.listRelatives(obj, shapes=True):
                groups.append(obj)

                # 結合後の名前と親は最後のメッシュで決まるので、手動で選択したときと同じアウトライナーの順 (ls の dag) で並べる
                shapes = cmds.ls(obj, dag=True, type="mesh", noIntermediate=True, long=True)
                mesh_transforms = [cmds.listRelatives(shape, parent=True, fullPath=True)[0] for shape in shapes]
                objects.extend(x for x in mesh_transforms if x not in objects)

            elif obj not in objects:
                objects.append(obj)

        if groups:
            if not objects:

                return

            cancel = "キャンセル"
            result = cmds.confirmDialog(title="Combine", message="グループ以下のすべてのメッシュを結合します", button=["OK", cancel], defaultButton="OK", cancelButton=cancel, dismissString=cancel)

            if result == cancel:

                return

        target = groups[0] if len(selection) == 1 and groups else None
        combine_skined_mesh(objects=objects, target=target)

    def onCombineOptions(self, *args):
        mel.eval("CombinePolygonsOptions")

    def onExportAnim(self, *args):
        mel.eval('ExportAnim')

    def onImportAnim(self, *args):
        mel.eval('ImportAnim')

    def onEditorSIWE(self, *args):
        import siweighteditor.siweighteditor
        siweighteditor.siweighteditor.Option()

    def onLabelEditor(self, *args):
        label_editor.main()

    def onCopyWeightOp(self, *args):
        mel.eval("CopySkinWeightsOptions")

    def onAriSymmetryChecker(self, *args):
        mel.eval("AriSymmetryChecker")

    def onAriCircleVertex(self, *args):
        mel.eval("AriCircleVertex")

    def onAriSelectEdgeLoopRing(self, *args):
        mel.eval("AriSelectEdgeLoopRing")

    def onAriStraightVertex(self, *args):
        mel.eval("AriStraightVertex")

    def onAriSplitPolygon(self, *args):
        mel.eval("AriSplitPolygon")

    def onQuadRemesher(self, *args):
        import QuadRemesher
        QuadRemesher.QuadRemesher()

    def onSimplygon(self, *args):
        mel.eval("SimplygonUI")

    def onExtract(self, *args):
        duplicate_faces(extract=True)

    def onDuplicate(self, *args):
        """"""
        selection = cmds.ls(selection=True)

        if selection:
            # コンポーネントも objectType が mesh を返すので、フェースの判定を先に行う
            if cmds.filterExpand(selection[0], selectionMask=34):
                duplicate_faces()

            elif cmds.objectType(selection[0]) in ('transform', 'mesh'):
                duplicate_object()

            else:
                return

    def onGetPos(self, *args):
        """選択オブジェクトの頂点座標を self.getpos_points に保持する。

        Shift 押下時はワールドスペース、そうでない場合はオブジェクトスペースで取得する。
        self.getpos_points は MFnMesh.getPoints() の返り値 (MPointArray) をそのまま保持する。
        """
        obj = cmds.ls(selection=True, flatten=True)[0]

        if ui.is_shift():
            self.getpos_points = nu.get_points(obj, space=om.MSpace.kWorld)
            nd.message("copy points (world space)")

        else:
            self.getpos_points = nu.get_points(obj, space=om.MSpace.kObject)
            nd.message("copy points (object space)")

    def onSetPos(self, *args):
        """self.getpos_points の頂点座標を選択オブジェクトにペーストする。

        Shift 押下時はワールドスペース、そうでない場合はオブジェクトスペースで設定する。
        オブジェクト選択時は全頂点、頂点選択時は選択頂点のインデックスに対してのみ適用する。
        self.getpos_points は MFnMesh.getPoints() の返り値 (MPointArray) を想定する。
        """
        selections = cmds.ls(selection=True, flatten=True)

        # 選択がない場合は終了
        if not selections:
            return

        # shift が押されている場合はワールドスペースにペースト
        if ui.is_shift():
            space = om.MSpace.kWorld
            nd.message("paste points (world space)")
        else:
            space = om.MSpace.kObject
            nd.message("paste points (object space)")

        # 選択モードによる分岐
        if cmds.selectMode(q=True, object=True):
            # オブジェクト選択の場合は全頂点にペースト
            for obj in selections:
                nu.set_points(obj, points=self.getpos_points, space=space)

        elif cmds.selectType(q=True, polymeshVertex=True):
            # 頂点選択の場合は選択頂点のみにペースト
            obj = nu.get_object(selections[0])

            current_points = nu.get_points(obj, space=space)
            new_points = [x for x in current_points]

            for vtx in selections:
                vid = int(re.search(r"\[(\d+)\]", vtx).group(1))
                new_points[vid] = self.getpos_points[vid]

            with ss.snapshot_state(targets=[obj], position=True):
                nu.set_points(obj, points=new_points, space=space)

    def onGoZ(self, *args):
        mel.eval('source "C:/Users/Public/Pixologic/GoZApps/Maya/GoZBrushFromMaya.mel"')


def showNNToolWindow():
    NN_ToolWindow().create()


def main():
    showNNToolWindow()


if __name__ == "__main__":
    main()