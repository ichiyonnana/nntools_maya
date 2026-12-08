"""ツールの概要."""
import shutil
import tempfile

import maya.cmds as cmds
import maya.OpenMayaUI as omui

if int(cmds.about(version=True)) >= 2025:
    from shiboken6 import wrapInstance
    from PySide6.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton
    from PySide6.QtCore import Qt, QSettings
else:
    from shiboken2 import wrapInstance
    from PySide2.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton
    from PySide2.QtCore import Qt, QSettings

from maya.app.general.mayaMixin import MayaQWidgetBaseMixin

import nnutil.core as nu
import nnutil.decorator as deco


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


class NN_ToolWindow(MayaQWidgetBaseMixin, QMainWindow):
    """ここにツールの説明."""

    def __init__(self, parent=None):
        """コンストラクタ.

        UIウィンドウの設定
        コンポーネント選択順序を保存するプリファレンスの設定

        Args:
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super(NN_ToolWindow, self).__init__(parent=parent)

        # cmds.window と cmds.deleteUI から window_name で引けるようにする
        self.setObjectName(window_name)
        self.setWindowFlags(Qt.Window | Qt.CustomizeWindowHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle(window_name)

        self.settings = QSettings("NNTools", window_name)

        cmds.selectPref(trackSelectionOrder=True)

        self.copied_objects = []

    def create(self):
        """ウィンドウの作成と表示."""
        self.layout()
        self.setFixedSize(self.sizeHint())

        if self.settings.value("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))

        self.show()

    def layout(self):
        """UI レイアウト."""
        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        outer_margin = round(1 * scale)
        spacing = round(2 * scale)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        column = QVBoxLayout(central_widget)
        column.setSpacing(spacing)
        column.setContentsMargins(outer_margin, outer_margin, outer_margin, outer_margin)

        row = QHBoxLayout()
        row.setSpacing(spacing)
        column.addLayout(row)

        for label, handler in (("Copy", self.on_copy), ("Paste", self.on_paste), ("Transfer", self.on_transfer)):
            button = QPushButton(label)
            button.clicked.connect(handler)
            row.addWidget(button)

    def moveEvent(self, event):
        """ウィンドウ位置の保存.

        Args:
            event (QMoveEvent): 移動イベント
        """
        self.settings.setValue("geometry", self.saveGeometry())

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


def maya_main_window():
    """Maya のメインウィンドウを取得する.

    Returns:
        QMainWindow: Maya のメインウィンドウ。取得できなければ None
    """
    main_window_ptr = omui.MQtUtil.mainWindow()

    if main_window_ptr is None:

        return None

    return wrapInstance(int(main_window_ptr), QMainWindow)


def main():
    """メイン関数."""
    # リロード後もクラス変数ではなく名前で既存のウィンドウを見つけられるよう cmds で閉じる
    if cmds.window(window_name, exists=True):
        cmds.deleteUI(window_name, window=True)

    NN_ToolWindow(parent=maya_main_window()).create()


if __name__ == "__main__":
    main()
