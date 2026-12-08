"""ツールの概要."""
import shutil
import tempfile

import maya.cmds as cmds

import nnutil.core as nu
import nnutil.decorator as deco
import nnutil.ui as ui


window_name = "NN_WeightEditor"


def _get_skincluster(obj):
    """オブジェクトの skinCluster を取得する

    Args:
        obj (str): 対象のオブジェクト

    Returns:
        str: skinCluster 名。無ければ None
    """
    skinclusters = cmds.ls(cmds.listHistory(obj), type="skinCluster") or []

    return skinclusters[0] if skinclusters else None


def _clear_weights_except(obj, skincluster, influences):
    """指定したインフルエンス以外のウェイトを全頂点で 0 にする

    正規化は行わない。

    Args:
        obj (str): 対象のオブジェクト
        skincluster (str): obj の skinCluster
        influences (list[str]): ウェイトを残すインフルエンス
    """
    clear_influences = nu.list_diff(cmds.skinCluster(skincluster, q=True, influence=True), influences)

    if not clear_influences:

        return

    cmds.skinPercent(skincluster, obj + ".vtx[*]", transformValue=[(influence, 0.0) for influence in clear_influences], normalize=False)


def _export_weight(skincluster, filename, dir):
    """skinCluster のウェイトを頂点の接続情報付きで XML にエクスポートする

    Args:
        skincluster (str): エクスポートする skinCluster
        filename (str): ウェイトファイル名
        dir (str): ウェイトファイルのディレクトリ
    """
    if nu.is_format_option_supported():
        cmds.deformerWeights(filename, export=True, vertexConnections=True, deformer=skincluster, format="XML", path=dir)
    else:
        cmds.deformerWeights(filename, export=True, vertexConnections=True, deformer=skincluster, path=dir)


def _duplicate_to_world(obj):
    """オブジェクトをルート直下に複製してトランスフォームをフリーズする

    頂点のローカル座標がワールド座標と一致する、頂点順の同じメッシュが得られる。

    Args:
        obj (str): 複製するオブジェクト

    Returns:
        str: 複製したオブジェクト
    """
    duplicated = cmds.duplicate(obj)[0]

    # 子のトランスフォームと skinCluster が使っていた Orig などの中間シェイプは不要
    children = cmds.listRelatives(duplicated, children=True, type="transform", fullPath=True) or []
    intermediates = cmds.ls(cmds.listRelatives(duplicated, shapes=True, fullPath=True) or [], intermediateObjects=True, long=True)

    if children + intermediates:
        cmds.delete(children + intermediates)

    if cmds.listRelatives(duplicated, parent=True):
        duplicated = cmds.parent(duplicated, world=True)[0]

    cmds.makeIdentity(duplicated, apply=True, translate=True, rotate=True, scale=True)

    return duplicated


def transfer_weight(source, targets):
    """ソースのウェイトをターゲットへワールド空間の位置で bilinear 転送する

    deformerWeights はオブジェクト空間の位置で対応付けるため、ソースとターゲットをそれぞれルート直下に複製してフリーズし、
    ソースのウェイトを index で写したソースの複製から、ターゲットの複製へ bilinear で転送する。
    その結果をターゲットへ index でインポートする。
    ターゲットがバインド済みなら現在の skinCluster を維持し、ソースのインフルエンスのうち足りないものを追加する。
    未バインドならソースと同じインフルエンスでバインドする。
    ターゲットにだけあるインフルエンスのウェイトは 0 にする。

    Args:
        source (str): ウェイトの転送元。skinCluster を持つこと
        targets (list[str]): ウェイトの転送先
    """
    source_skincluster = _get_skincluster(source)

    if not source_skincluster:
        cmds.warning("%s に skinCluster がありません" % source)

        return

    influences = cmds.skinCluster(source_skincluster, q=True, influence=True)
    max_influence = cmds.skinCluster(source_skincluster, q=True, maximumInfluences=True)

    temp_dir = tempfile.mkdtemp().replace("\\", "/") + "/"
    source_filename = "source.xml"
    world_source_filename = "world_source.xml"
    duplicated_filename = "duplicated.xml"

    try:
        _export_weight(source_skincluster, source_filename, temp_dir)

        duplicated_source = _duplicate_to_world(source)

        try:
            duplicated_source_skincluster = cmds.skinCluster(*influences, duplicated_source, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

            # import は Python の予約語なのでショートネームで指定する
            cmds.deformerWeights(source_filename, im=True, method="index", deformer=duplicated_source_skincluster, path=temp_dir)
            _export_weight(duplicated_source_skincluster, world_source_filename, temp_dir)

        finally:
            cmds.delete(duplicated_source)

        for target in targets:
            if target == source:
                continue

            duplicated = _duplicate_to_world(target)

            try:
                duplicated_skincluster = cmds.skinCluster(*influences, duplicated, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

                cmds.deformerWeights(world_source_filename, im=True, method="bilinear", deformer=duplicated_skincluster, path=temp_dir)
                _export_weight(duplicated_skincluster, duplicated_filename, temp_dir)

            finally:
                cmds.delete(duplicated)

            target_skincluster = _get_skincluster(target)

            if target_skincluster:
                target_influences = cmds.skinCluster(target_skincluster, q=True, influence=True)
                missing = nu.list_diff(influences, target_influences)

                if missing:
                    cmds.skinCluster(target_skincluster, e=True, addInfluence=missing, weight=0)

            else:
                target_skincluster = cmds.skinCluster(*influences, target, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

            cmds.deformerWeights(duplicated_filename, im=True, method="index", deformer=target_skincluster, path=temp_dir)
            _clear_weights_except(target, target_skincluster, influences)
            cmds.skinCluster(target_skincluster, e=True, forceNormalizeWeights=True)

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


class NN_ToolWindow(object):
    """ここにツールの説明."""

    window_width = 251
    window_height = 220

    def __init__(self):
        """コンストラクタ.

        UIウィンドウの設定
        コンポーネント選択順序を保存するプリファレンスの設定
        Undo チャンク用のフラグ初期化
        """
        self.window = window_name
        self.title = window_name
        self.size = (self.window_width, self.window_height)

        cmds.selectPref(trackSelectionOrder=True)

        self.is_chunk_open = False

        self.copied_objects = []

    def create(self):
        """ウィンドウの作成."""
        if cmds.window(self.window, exists=True):
            cmds.deleteUI(self.window, window=True)

        self.window = cmds.window(
            self.window,
            t=self.title,
            widthHeight=self.size,
            sizeable=False,
            maximizeButton=False,
            minimizeButton=False,
            resizeToFitChildren=True
        )

        self.layout()
        cmds.showWindow(self.window)

    def layout(self):
        """UI レイアウト."""
        with ui.column_layout():
            with ui.row_layout():
                ui.button(label="Copy", c=self.on_copy)
                ui.button(label="Paste", c=self.on_paste)
                ui.button(label="Transfer", c=self.on_transfer)

    def on_copy(self, *args):
        """選択オブジェクトをウェイトの転送元として保存する."""
        self.copied_objects = cmds.ls(selection=True, objectsOnly=True, long=True)

    @deco.undo_chunk
    def on_paste(self, *args):
        """Copy したオブジェクトの先頭から選択オブジェクトへウェイトを転送する."""
        if not self.copied_objects:
            cmds.warning("Copy されたオブジェクトがありません")

            return

        source = self.copied_objects[0]

        if not cmds.objExists(source):
            cmds.warning("%s が存在しません" % source)

            return

        targets = cmds.ls(selection=True, objectsOnly=True, long=True)

        if not targets:
            cmds.warning("転送先のオブジェクトを選択してください")

            return

        transfer_weight(source, targets)

    @deco.undo_chunk
    def on_transfer(self, *args):
        """第一選択から他の選択オブジェクトへウェイトを転送する."""
        selections = cmds.ls(selection=True, objectsOnly=True, long=True)

        if len(selections) < 2:
            cmds.warning("転送元と転送先のオブジェクトを選択してください")

            return

        transfer_weight(selections[0], selections[1:])


def main():
    """メイン関数."""
    NN_ToolWindow().create()


if __name__ == "__main__":
    main()
