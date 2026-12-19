"""ツールの概要."""
import maya.cmds as cmds
import maya.api.OpenMaya as om

import nnutil.ui as ui

window_name = "NN_Normal"


def fix_normal(shape, normals, face_ids, vertex_ids):
    """頂点フェース法線を設定し、再評価で元に戻らないように固定する.

    Args:
        shape (str): 対象のメッシュシェイプ
        normals (list[MVector]): 設定するオブジェクト空間の法線
        face_ids (list[int]): normals の各要素に対応するフェースの ID
        vertex_ids (list[int]): normals の各要素に対応する頂点の ID
    """
    fn_mesh = om.MFnMesh(om.MGlobal.getSelectionListByName(shape).getDagPath(0))
    fn_mesh.setFaceVertexNormals(normals, face_ids, vertex_ids)
    fn_mesh.updateSurface()

    # 設定した法線は skinCluster の後段の polyNormalPerVertex に入り、そのままではポーズに追従しない
    # ベイクで Orig シェイプに移して追従させる
    cmds.bakePartialHistory(shape, prePostDeformers=True)


class NN_ToolWindow(object):
    """ここにツールの説明."""

    window_width = 10
    window_height = 10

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

    def create(self):
        """ウィンドウの作成."""
        if cmds.window(self.window, exists=True):
            cmds.deleteUI(self.window, window=True)

        # プリファレンスの有無による分岐
        if cmds.windowPref(self.window, exists=True):
            # ウィンドウのプリファレンスがあれば位置だけ保存して削除
            position = cmds.windowPref(self.window, q=True, topLeftCorner=True)
            cmds.windowPref(self.window, remove=True)

            # 前回位置に指定したサイズで表示
            self.window = cmds.window(
                self.window,
                t=self.title,
                widthHeight=self.size,
                sizeable=False,
                maximizeButton=False,
                minimizeButton=False,
                resizeToFitChildren=True,
                topLeftCorner=position
            )

        else:
            # プリファレンスがなければデフォルト位置に指定サイズで表示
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
                ui.header(label="Offset", height=ui.height(1.25))
                ui.radio_collection()
                ui.radio_button(label="Add", width=ui.width(2.5))
                ui.radio_button(label="Mul", width=ui.width(2.5))
                ui.radio_button(label="Rot", width=ui.width(2.5))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="X")
                ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001, width=ui.width(1.75))
                ui.button(label="-0.5", width=ui.width(1.25))
                ui.button(label="-0.1", width=ui.width(1.25))
                ui.button(label="+0.1", width=ui.width(1.25))
                ui.button(label="+0.5", width=ui.width(1.25))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Y")
                ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001, width=ui.width(1.75))
                ui.button(label="-0.5", width=ui.width(1.25))
                ui.button(label="-0.1", width=ui.width(1.25))
                ui.button(label="+0.1", width=ui.width(1.25))
                ui.button(label="+0.5", width=ui.width(1.25))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Z")
                ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001, width=ui.width(1.75))
                ui.button(label="-0.5", width=ui.width(1.25))
                ui.button(label="-0.1", width=ui.width(1.25))
                ui.button(label="+0.1", width=ui.width(1.25))
                ui.button(label="+0.5", width=ui.width(1.25))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Overwrite")

            ui.separator(width=ui.width(10), height=ui.height(0.5))

            with ui.row_layout():
                ui.header(label="Spherize")
                ui.button(label="1%", c=self.on_test, width=ui.width(1.5))
                ui.button(label="10%", c=self.on_test, width=ui.width(1.5))
                ui.button(label="25%", c=self.on_test, width=ui.width(1.5))
                ui.button(label="50%", c=self.on_test, width=ui.width(1.5))
                ui.button(label="100%", c=self.on_test, width=ui.width(1.5))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Smooth", c=self.on_test)
                ui.eb_float(v=0.25, min=0.0, max=1.0, step=0.001)
                ui.float_slider(value=0.25, min=0.0, max=1.0, step=0.001, width=ui.width(4))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Average", c=self.on_test)
                ui.eb_float(v=0.25, min=0.0, max=1.0, step=0.001)
                ui.float_slider(value=0.25, min=0.0, max=1.0, step=0.001, width=ui.width(4))

            ui.separator(width=ui.width(10), height=ui.height(0.5))

            with ui.row_layout():
                ui.header(label="Func")
                ui.button(label="Reverse", c=self.on_test)
                ui.button(label="Reset", c=self.on_test)
                ui.button(label="Unlock", c=self.on_test)
                ui.button(label="CleanUp", c=self.on_test)

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Copy", c=self.on_test)
                ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001)
                ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001)
                ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001)

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Paste", c=self.on_test)

            ui.separator(width=ui.width(10), height=ui.height(0.5))

    def on_test(self, *args):
        """Testハンドラ."""
        pass


def main():
    """メイン関数."""
    NN_ToolWindow().create()


if __name__ == "__main__":
    main()
