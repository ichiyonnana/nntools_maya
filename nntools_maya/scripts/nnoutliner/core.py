"""正規表現でノード名を絞り込んでノードを一覧表示するアウトライナー."""
import re

import maya.cmds as cmds
import maya.api.OpenMaya as om
import maya.OpenMayaUI as omui

if int(cmds.about(version=True)) >= 2025:
    from shiboken6 import wrapInstance
    from PySide6.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QLineEdit, QLabel, QRadioButton, QCheckBox, QListWidget, QListWidgetItem, QAbstractItemView
    from PySide6.QtCore import Qt, QSettings
    from PySide6.QtGui import QColor, QIcon
else:
    from shiboken2 import wrapInstance
    from PySide2.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QLineEdit, QLabel, QRadioButton, QCheckBox, QListWidget, QListWidgetItem, QAbstractItemView
    from PySide2.QtCore import Qt, QSettings
    from PySide2.QtGui import QColor, QIcon

from maya.app.general.mayaMixin import MayaQWidgetBaseMixin

window_name = "NN_Outliner"

# 正規表現として受け入れられないパターンのときのエディットボックスの枠
invalid_pattern_style = "QLineEdit { border: 1px solid rgb(128, 32, 32); }"

# リストの非 DAG ノードの文字色
non_dag_text_color = (96, 160, 192)

# ノードタイプにも継承元にもアイコンが無いときのアイコン
default_icon_name = "out_default.png"

# 設定を保存する optionVar の名前と初期値
option_sort_by_name = ("NN_Outliner_sortByName", False)
option_ignore_case = ("NN_Outliner_ignoreCase", True)
option_non_dag = ("NN_Outliner_nonDag", False)


def load_option(option):
    """optionVar から真偽値の設定を読み込む.

    Args:
        option (tuple[str, bool]): optionVar の名前と、保存されていないときの初期値

    Returns:
        bool: 設定値
    """
    name, default = option

    if not cmds.optionVar(exists=name):
        return default

    return bool(cmds.optionVar(q=name))


def save_option(option, value):
    """真偽値の設定を optionVar に保存する.

    Args:
        option (tuple[str, bool]): optionVar の名前と初期値
        value (bool): 保存する値
    """
    cmds.optionVar(intValue=(option[0], int(value)))


def get_icon_type(dag_path):
    """アイコンを決めるノードタイプを取得する.

    Maya のアウトライナーと同じく、シェイプを持つトランスフォームはシェイプのタイプにする。

    Args:
        dag_path (om.MDagPath): ノードの DAG パス

    Returns:
        str: ノードタイプ名
    """
    if dag_path.apiType() == om.MFn.kTransform:
        for i in range(dag_path.childCount()):
            child = om.MFnDagNode(dag_path.child(i))

            if child.object().hasFn(om.MFn.kShape) and not child.isIntermediateObject:
                return child.typeName

    return om.MFnDependencyNode(dag_path.node()).typeName


def get_dag_nodes():
    """シェイプを除いた DAG ノードを DAG 順 (深さ優先) で取得する.

    Returns:
        list[tuple[str, str, str, str]]: (フルパス, 一意に特定できる最短のパス, ノード名, アイコンのノードタイプ) のリスト
    """
    nodes = []
    it = om.MItDag(om.MItDag.kDepthFirst)

    while not it.isDone():
        dag_path = it.getPath()
        full_path = dag_path.fullPathName()

        # ワールドノードはパスが空文字列になる
        if full_path and not dag_path.node().hasFn(om.MFn.kShape):
            nodes.append((full_path, dag_path.partialPathName(), full_path.rsplit("|", 1)[-1], get_icon_type(dag_path)))

        it.next()

    return nodes


def get_non_dag_nodes():
    """DAG ノード以外のノードを取得する.

    Returns:
        list[tuple[str, str, str, str]]: (ノード名, ノード名, ノード名, ノードタイプ) のリスト。get_dag_nodes と同じ形式
    """
    nodes = []
    it = om.MItDependencyNodes()

    while not it.isDone():
        node = it.thisNode()

        if not node.hasFn(om.MFn.kDagNode):
            fn = om.MFnDependencyNode(node)
            nodes.append((fn.name(), fn.name(), fn.name(), fn.typeName))

        it.next()

    return nodes


class IconProvider(object):
    """ノードタイプからアウトライナーのアイコンを取得する. 一度読み込んだアイコンはタイプごとに使い回す."""

    def __init__(self):
        """コンストラクタ."""
        self.icon_names = set(cmds.resourceManager(nameFilter="out_*") or [])
        self.icons = {}

    def get(self, node_type):
        """ノードタイプのアイコンを取得する.

        タイプ自身のアイコン (out_<タイプ>.png) が無ければ、継承元のタイプを近い順に探す。

        Args:
            node_type (str): ノードタイプ名

        Returns:
            QIcon: アイコン
        """
        if node_type not in self.icons:
            # inherited は基底から順に並ぶので、逆順にしてタイプ自身から探す
            types = cmds.nodeType(node_type, isTypeName=True, inherited=True) or [node_type]
            names = ["out_%s.png" % x for x in reversed(types)]
            icon_name = next((x for x in names if x in self.icon_names), default_icon_name)
            self.icons[node_type] = QIcon(":/" + icon_name)

        return self.icons[node_type]


class NN_ToolWindow(MayaQWidgetBaseMixin, QMainWindow):
    """エディットボックスの正規表現にノード名がマッチするノードを一覧表示するウィンドウ."""

    window_width = 300
    window_height = 400

    def __init__(self, parent=None):
        """コンストラクタ.

        Args:
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super(NN_ToolWindow, self).__init__(parent=parent)

        # cmds.window と cmds.deleteUI から window_name で引けるようにする
        self.setObjectName(window_name)
        self.setWindowFlags(Qt.Window | Qt.CustomizeWindowHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle(window_name)

        self.settings = QSettings("NNTools", window_name)

        self.icon_provider = IconProvider()

        # [更新] 時点のシーンの DAG ノード。get_dag_nodes の返り値
        self.nodes = []

        # [更新] 時点のシーンの非 DAG ノード。get_non_dag_nodes の返り値
        self.non_dag_nodes = []

        # 最後に正規表現として受け入れたパターン
        self.pattern_text = ""

        # リストの各行に対応するノードのフルパス
        self.node_paths = []

        # リアルタイム同期の scriptJob の ID。同期していなければ None
        self.sync_job = None

    def create(self):
        """ウィンドウの作成と表示."""
        # resize で resizeEvent が保存値を上書きする前に読んでおく
        geometry = self.settings.value("geometry")

        self.layout()

        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        self.resize(int(self.window_width * scale), int(self.window_height * scale))

        if geometry:
            self.restoreGeometry(geometry)

        self.show()

        self.collect_nodes()
        self.update_list()

    def layout(self):
        """UI レイアウト."""
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        row = QHBoxLayout()
        self.le_pattern = QLineEdit()
        self.le_pattern.textChanged.connect(self.on_pattern_changed)
        row.addWidget(self.le_pattern)
        button = QPushButton("更新")
        button.clicked.connect(self.on_update)
        row.addWidget(button)
        root.addLayout(row)

        sort_by_name = load_option(option_sort_by_name)
        row = QHBoxLayout()
        row.addWidget(QLabel("ソート順"))
        self.rb_sort_path = QRadioButton("フルパス")
        self.rb_sort_path.setChecked(not sort_by_name)
        row.addWidget(self.rb_sort_path)
        self.rb_sort_name = QRadioButton("ノード名")
        self.rb_sort_name.setChecked(sort_by_name)
        row.addWidget(self.rb_sort_name)
        row.addStretch()
        root.addLayout(row)

        # 非DAGノードと手動反映の左端を揃えるため 2 行をまとめてグリッドにする
        grid = QGridLayout()
        self.cb_ignore_case = QCheckBox("大文字小文字を無視")
        self.cb_ignore_case.setChecked(load_option(option_ignore_case))
        grid.addWidget(self.cb_ignore_case, 0, 0, Qt.AlignLeft)
        self.cb_non_dag = QCheckBox("非DAGノード")
        self.cb_non_dag.setChecked(load_option(option_non_dag))
        grid.addWidget(self.cb_non_dag, 0, 1, Qt.AlignLeft)
        self.cb_sync_selection = QCheckBox("リアルタイム同期")
        grid.addWidget(self.cb_sync_selection, 1, 0, Qt.AlignLeft)
        button = QPushButton("手動反映")
        button.clicked.connect(self.on_reflect_selection)
        grid.addWidget(button, 1, 1, Qt.AlignLeft)
        grid.setColumnStretch(2, 1)
        root.addLayout(grid)

        self.node_list = QListWidget()
        self.node_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.node_list.itemSelectionChanged.connect(self.on_select_items)
        root.addWidget(self.node_list)

        # ラジオボタンは選択された側と外れた側の両方で toggled が来るので、選択された側だけ扱う
        self.rb_sort_path.toggled.connect(lambda checked: checked and self.on_change_option())
        self.rb_sort_name.toggled.connect(lambda checked: checked and self.on_change_option())
        self.cb_ignore_case.toggled.connect(self.on_change_option)
        self.cb_non_dag.toggled.connect(self.on_change_option)
        self.cb_sync_selection.toggled.connect(self.on_change_sync_selection)

    def start_sync(self):
        """シーンの選択が変わるたびにリストの選択へ反映する scriptJob を開始する."""
        if self.sync_job is None:
            # ウィンドウを親にしてウィンドウと一緒に破棄されるようにする
            self.sync_job = cmds.scriptJob(event=["SelectionChanged", self.on_reflect_selection], parent=window_name)

    def stop_sync(self):
        """リアルタイム同期の scriptJob を終了する."""
        if self.sync_job is not None and cmds.scriptJob(exists=self.sync_job):
            cmds.scriptJob(kill=self.sync_job, force=True)

        self.sync_job = None

    def on_change_sync_selection(self, checked):
        """リアルタイム同期を開始・終了する.

        開始したときはその時点のシーンの選択をリストに反映する。

        Args:
            checked (bool): チェックボックスの状態
        """
        if checked:
            self.start_sync()
            self.on_reflect_selection()
        else:
            self.stop_sync()

    def get_flags(self):
        """正規表現のフラグを UI から取得する.

        Returns:
            int: re.compile に渡すフラグ
        """
        return re.IGNORECASE if self.cb_ignore_case.isChecked() else 0

    def update_list(self):
        """最後に受け入れた正規表現にノード名がマッチするノードでリストを作り直す.

        シーンを検索し直さず、[更新] 時点のノードから絞り込む。
        """
        pattern = re.compile(self.pattern_text, self.get_flags())
        nodes = [x for x in self.nodes if pattern.search(x[2])]

        if self.cb_non_dag.isChecked():
            non_dag_nodes = [x for x in self.non_dag_nodes if pattern.search(x[2])]
        else:
            non_dag_nodes = []

        # フルパス順は DAG ノードを get_dag_nodes の DAG 順のまま並べ、非 DAG ノードを辞書順で後ろにまとめる
        if self.rb_sort_name.isChecked():
            nodes = sorted(nodes + non_dag_nodes, key=lambda x: x[2])
        else:
            nodes = nodes + sorted(non_dag_nodes, key=lambda x: x[2])

        self.node_paths = [x[0] for x in nodes]

        non_dag_set = set(non_dag_nodes)
        color = QColor(*non_dag_text_color)

        # リストを空にしたときの選択変更でシーンの選択を外さないようにする
        self.node_list.blockSignals(True)
        self.node_list.clear()

        for node in nodes:
            item = QListWidgetItem(self.icon_provider.get(node[3]), node[1])

            if node in non_dag_set:
                item.setForeground(color)

            self.node_list.addItem(item)

        self.node_list.blockSignals(False)

    def collect_nodes(self):
        """シーンの DAG ノードと非 DAG ノードを取得し直す."""
        self.nodes = get_dag_nodes()
        self.non_dag_nodes = get_non_dag_nodes()

    def on_update(self, *args):
        """シーンのノードを検索し直してリストを作り直す.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.collect_nodes()
        self.update_list()

    def on_pattern_changed(self, text):
        """入力中のパターンが正規表現として受け入れられればリストに反映する.

        受け入れられなければエディットボックスの枠を暗い赤にし、リストは最後に受け入れたパターンの結果のままにする。

        Args:
            text (str): エディットボックスの文字列
        """
        try:
            re.compile(text, self.get_flags())
        except re.error:
            self.le_pattern.setStyleSheet(invalid_pattern_style)

            return

        self.le_pattern.setStyleSheet("")
        self.pattern_text = text
        self.update_list()

    def on_change_option(self, *args):
        """ソート順・大文字小文字・非 DAG ノードの設定を保存してリストを作り直す.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        save_option(option_sort_by_name, self.rb_sort_name.isChecked())
        save_option(option_ignore_case, self.cb_ignore_case.isChecked())
        save_option(option_non_dag, self.cb_non_dag.isChecked())

        self.update_list()

    def on_select_items(self):
        """リストで選択したノードをシーンで選択する."""
        rows = sorted(self.node_list.row(x) for x in self.node_list.selectedItems())
        paths = [self.node_paths[i] for i in rows if cmds.objExists(self.node_paths[i])]

        if paths:
            cmds.select(paths, replace=True)
        else:
            cmds.select(clear=True)

    def on_reflect_selection(self, *args):
        """シーンで選択されているノードをリストで選択状態にする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        selection = set(cmds.ls(selection=True, long=True) or [])

        # リストの選択をシーンへ書き戻さないようにする
        self.node_list.blockSignals(True)
        self.node_list.clearSelection()

        for i, path in enumerate(self.node_paths):
            if path in selection:
                self.node_list.item(i).setSelected(True)

        self.node_list.blockSignals(False)

    def closeEvent(self, event):
        """ウィンドウを閉じたらリアルタイム同期をやめる.

        Args:
            event (QCloseEvent): クローズイベント
        """
        self.stop_sync()
        super(NN_ToolWindow, self).closeEvent(event)

    def moveEvent(self, event):
        """ウィンドウ位置の保存.

        Args:
            event (QMoveEvent): 移動イベント
        """
        self.settings.setValue("geometry", self.saveGeometry())

    def resizeEvent(self, event):
        """ウィンドウサイズの保存.

        Args:
            event (QResizeEvent): リサイズイベント
        """
        super(NN_ToolWindow, self).resizeEvent(event)
        self.settings.setValue("geometry", self.saveGeometry())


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
