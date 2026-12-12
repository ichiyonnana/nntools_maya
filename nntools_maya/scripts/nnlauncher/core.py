"""
ツールの概要
"""
import sys

import maya.cmds as cmds

import nnutil.core as nu
import nnutil.decorator as deco
import nnutil.ui as ui
import nnutil.display as nd

if int(cmds.about(version=True)) >= 2025:
    from PySide6 import QtGui
else:
    from PySide2 import QtGui

window_name = "NN_Launcher"
window = None


def get_window():
    return window


class NN_ToolWindow(object):
    all_modules = [
        "nnmirror",
        "nnuvtoolkit",
        "nncamera",
        "nnringwidth",
        "nncurve",
        "nnsimplify",
        "nnstraighten",
        "nnlattice",
        "nnlauncher",
        "nnnormal",
        "nnvcolor",
        "nnskin",
        "nnsubdiv",
        "nnanim",
        "nntransform",
        "nnsweep",
        "nnalign",
        "nnprimitive",
        "nndeform",
        "nntexture",
        "nnline",
        "nnweighteditor",
        "nnoutliner",
        ]

    def __init__(self):
        self.window = window_name
        self.title = window_name
        self.size = (280, 240)

        self.common_button_height = 1.5

        self.is_chunk_open = False

    def create(self):
        if cmds.window(self.window, exists=True):
            cmds.deleteUI(self.window, window=True)

        cursor_pos = QtGui.QCursor().pos()
        position = (cursor_pos.y(), cursor_pos.x())

        # 保存済みの位置が topLeftCorner より優先されるのでプリファレンスを削除する
        if cmds.windowPref(self.window, exists=True):
            cmds.windowPref(self.window, remove=True)

        # カーソル位置に指定したサイズで表示
        cmds.window(
            self.window,
            t=self.title,
            maximizeButton=False,
            minimizeButton=False,
            topLeftCorner=position,
            widthHeight=self.size,
            sizeable=False,
            resizeToFitChildren=True
            )

        self.layout()
        cmds.showWindow(self.window)

    def layout(self):
        with ui.column_layout():
            with ui.row_layout():
                ui.header(label="Edit:")
                ui.button(label="Mirror", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onMirror)
                ui.button(label="UV", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onUV)
                ui.button(label="Camera", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onCamera)
                ui.button(label="Outliner", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onOutliner)

            with ui.row_layout():
                ui.header(label="Align:")
                ui.button(label="RingWidth", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onRingWidth)
                ui.button(label="Curve", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onCurve)
                ui.button(label="Simplify", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onSimplify)
                ui.button(label="Straighten", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onStraighten)

            with ui.row_layout():
                ui.header(label="Util:")
                ui.button(label="Lattice", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onLattice)
                ui.button(label="Normal", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onNormal)
                ui.button(label="VColor", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onVColor)
                ui.button(label="Sweep", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onSweep)

            with ui.row_layout():
                ui.header(label="Etc:")
                ui.button(label="Weight", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onWeightEditor)
                ui.button(label="Skin", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onSKin)
                ui.button(label="Subdiv", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onSubdiv)
                ui.button(label="Transform", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onTransform)

            with ui.row_layout():
                ui.header(label="Misc:")
                ui.button(label="Align", width=ui.width(2.2), height=ui.height(self.common_button_height/2), c=self.onAlign)
                ui.button(label="Primitive", width=ui.width(2.2), height=ui.height(self.common_button_height/2), c=self.onPrimitive)
                ui.button(label="Deform", width=ui.width(2.2), height=ui.height(self.common_button_height/2), c=self.onDeform)
                ui.button(label="Texture", width=ui.width(2.2), height=ui.height(self.common_button_height/2), c=self.onTexture)

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Line", width=ui.width(2.2), height=ui.height(self.common_button_height/2), c=self.onLine)
                ui.button(label="Anim", width=ui.width(2.2), height=ui.height(self.common_button_height/2), c=self.onAnim)

            ui.separator(height=ui.height(0.5))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Close All", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onCloseAll)
                ui.button(label="Reload All", width=ui.width(2.2), height=ui.height(self.common_button_height), c=self.onReloadAll)
                ui.button(label="Close", width=ui.width(4.4), height=ui.height(self.common_button_height), c=self.onClose)

    def _reset_window_pref(self, module):
        """Alt が押されていればツールのウィンドウを閉じて windowPref を削除する"""
        if not ui.is_alt():
            return

        name = module.window_name
        if cmds.window(name, exists=True):
            cmds.deleteUI(name, window=True)

        if cmds.windowPref(name, exists=True):
            cmds.windowPref(name, remove=True)

    def onMirror(self, *args):
        """"""
        import nnmirror.core
        self._reset_window_pref(nnmirror.core)
        nnmirror.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onUV(self, *args):
        """"""
        import nnuvtoolkit.core
        self._reset_window_pref(nnuvtoolkit.core)
        nnuvtoolkit.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onCamera(self, *args):
        """"""
        import nncamera.core
        self._reset_window_pref(nncamera.core)
        nncamera.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onOutliner(self, *args):
        """"""
        import nnoutliner.core
        self._reset_window_pref(nnoutliner.core)
        nnoutliner.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onRingWidth(self, *args):
        """"""
        import nnringwidth.core
        self._reset_window_pref(nnringwidth.core)
        nnringwidth.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onCurve(self, *args):
        """"""
        import nncurve.core
        self._reset_window_pref(nncurve.core)
        nncurve.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onSimplify(self, *args):
        """"""
        import nnsimplify.core
        self._reset_window_pref(nnsimplify.core)
        nnsimplify.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onStraighten(self, *args):
        """"""
        import nnstraighten.core
        self._reset_window_pref(nnstraighten.core)
        nnstraighten.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onAlign(self, *args):
        """"""
        import nnalign.core
        self._reset_window_pref(nnalign.core)
        nnalign.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onPrimitive(self, *args):
        """"""
        import nnprimitive.core
        self._reset_window_pref(nnprimitive.core)
        nnprimitive.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onDeform(self, *args):
        """"""
        import nndeform.core
        self._reset_window_pref(nndeform.core)
        nndeform.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onTexture(self, *args):
        """"""
        import nntexture.core
        self._reset_window_pref(nntexture.core)
        nntexture.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onLine(self, *args):
        """"""
        import nnline.core
        self._reset_window_pref(nnline.core)
        nnline.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onLattice(self, *args):
        """"""
        import nnlattice.core
        self._reset_window_pref(nnlattice.core)
        nnlattice.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onNormal(self, *args):
        """"""
        import nnnormal.core
        self._reset_window_pref(nnnormal.core)
        nnnormal.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onVColor(self, *args):
        """"""
        import nnvcolor.core
        self._reset_window_pref(nnvcolor.core)
        nnvcolor.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onSweep(self, *args):
        """"""
        import nnsweep.core
        self._reset_window_pref(nnsweep.core)
        nnsweep.core.main()        
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onSKin(self, *args):
        """"""
        import nnskin.core
        self._reset_window_pref(nnskin.core)
        nnskin.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onSubdiv(self, *args):
        """"""
        import nnsubdiv.core
        self._reset_window_pref(nnsubdiv.core)
        nnsubdiv.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onAnim(self, *args):
        """"""
        import nnanim.core
        self._reset_window_pref(nnanim.core)
        nnanim.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onWeightEditor(self, *args):
        """"""
        import nnweighteditor.core
        self._reset_window_pref(nnweighteditor.core)
        nnweighteditor.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onTransform(self, *args):
        """"""
        import nntransform.core
        self._reset_window_pref(nntransform.core)
        nntransform.core.main()
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onCloseAll(self, *args):
        """全ての NNTools ダイアログを閉じる"""
        for module_name in self.all_modules:
            try:
                # Reload All で sys.modules から消えた後はパッケージだけでは core が属性に無いので、core まで import する
                module = __import__(module_name + ".core")
            except ImportError as e:
                cmds.warning("%s を読み込めません: %s" % (module_name, e))
                continue

            try:
                # ランチャー自身は Shift の有無に従って最後に閉じる
                if module.core.window_name == self.window:
                    continue

                if cmds.window(module.core.window_name, exists=True):
                    cmds.deleteUI(module.core.window_name, window=True)
            except Exception as e:
                print(e)
                continue

        if not ui.is_shift():
            if cmds.window(self.window, exists=True):
                cmds.deleteUI(self.window, window=True)

    def onReloadAll(self, *args):
        """全ての NNTools のモジュールをリロードする

        パッケージとそのサブモジュールを sys.modules から削除し、次回の import で読み直させる。
        各モジュール内で import しているモジュールも含めて更新するため、reload ではなく削除する。
        """
        packages = self.all_modules + ["nnutil", "nnmisc"]

        for module_name in list(sys.modules):
            if any(module_name == p or module_name.startswith(p + ".") for p in packages):
                print("reload %s" % module_name)
                del sys.modules[module_name]

        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)

    def onClose(self, *args):
        """ランチャーを閉じる"""
        if not ui.is_shift():
            cmds.deleteUI(self.window, window=True)


def smart_launch():
    """選択オブジェクト等から自動で適切なツールを起動する"""
    print("smart_launch")


def main():
    """ウインドウの表示
    
    すでに表示されていた場合は閉じるだけ
    """
    global window
    window = NN_ToolWindow()

    if cmds.window(window.window, exists=True):
        cmds.deleteUI(window.window, window=True)

    else:
        window.create()


if __name__ == "__main__":
    main()
