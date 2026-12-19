"""

"""
import math

import maya.cmds as cmds

import nnutil.core as nu
import nnutil.curve as nc
import nnutil.ui as ui
import nnutil.display as nd


window_name = "NN_Simplify"
window = None


def get_window():
    return window


window_width = 240
header_width = 50

equalize_span = 16
smooth_span = 16


@nu.no_warning
def simplify_edges(edges=None, span=4, keep_ratio=True, surface_constraint=False, preserve_uv=False, edge_constraint=False):
    """ 指定した連続エッジの形状を簡略化する

    Args:
        edges: 簡略化対象のエッジ列
        span: 簡略化に使用するカーブのスパン数｡ 0 で直線､ n で n+2 のスパン数になる
        surface_constraint: True でサーフェスに拘束して移動する
        preserve_uv: True で UV を保持して移動する
        edge_constraint: True でエッジに拘束して移動する｡ surface_constraint が True なら無視する
    """

    if not edges:
        edges = cmds.filterExpand(cmds.ls(selection=True, flatten=True), sm=32) or []

    if not edges:
        return

    edges_list = nu.get_all_polylines(edges)
    span_f = math.floor(span)
    span_c = math.ceil(span)

    for i, target_edges in enumerate(edges_list):

        if span_f == span_c:
            print("fast mode")
            curve1 = nc.make_curve_from_edges(target_edges, n=span_f)
            vertices = nu.sort_vertices(nu.to_vtx(target_edges))
            nc.match_direction(curve1, vertices)
            nc.fit_vertices_to_curve(vertices, curve=curve1, keep_ratio=keep_ratio, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)
            cmds.delete(curve1)

        else:
            alpha = math.fmod(span, 1.0)
            curve1 = nc.make_curve_from_edges(target_edges, n=span_f)
            curve2 = nc.make_curve_from_edges(target_edges, n=span_c)
            vertices = nu.sort_vertices(nu.to_vtx(target_edges))
            nc.match_direction(curve1, vertices)
            nc.match_direction(curve2, vertices)
            nc.fit_vertices_to_curve_lerp(
                vertices,
                curve1=curve1,
                curve2=curve2,
                alpha=alpha,
                keep_ratio=keep_ratio,
                surface_constraint=surface_constraint,
                preserve_uv=preserve_uv,
                edge_constraint=edge_constraint,
            )
            cmds.delete(curve1)
            cmds.delete(curve2)

    print("finish")


@nu.no_warning
def smooth_edges(edges=None, span=4, smooth=1, keep_ratio=True, surface_constraint=False, preserve_uv=False, edge_constraint=False):
    """ 指定した連続エッジの形状を平滑化する

    Args:
        edges: 平滑化対象のエッジ列
        span: 簡略化に使用するカーブのスパン数｡ 0 で直線､ n で n+2 のスパン数になる
        smooth: スムースの反復回数
        surface_constraint: True でサーフェスに拘束して移動する
        preserve_uv: True で UV を保持して移動する
        edge_constraint: True でエッジに拘束して移動する｡ surface_constraint が True なら無視する
    """
    if not edges:
        edges = cmds.filterExpand(cmds.ls(selection=True, flatten=True), sm=32) or []

    if not edges:
        return

    edges_list = nu.get_all_polylines(edges)

    for i, target_edges in enumerate(edges_list):
        print(f"{i}/{len(edges_list)}")
        curve = nc.make_curve_from_edges(target_edges, n=span)
        cmds.smoothCurve(f"{curve}.cv[*]", ch=1, rpo=1, s=smooth)
        vertices = nu.sort_vertices(nu.to_vtx(target_edges))
        nc.match_direction(curve, vertices)
        nc.fit_vertices_to_curve(vertices, curve, keep_ratio=keep_ratio, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)
        cmds.delete(curve)

    print("finish")


@nu.no_warning
def equalize_edges(edges=None, multiplier=1.0, surface_constraint=False, preserve_uv=False, edge_constraint=False):
    """ 指定したエッジの間隔を均一にする

    Argas:
        edges (list[MeshEdge]): 均一化対象のエッジ列
        multiplier (float, optinal): エッジ長の比率の指数
        surface_constraint: True でサーフェスに拘束して移動する
        preserve_uv: True で UV を保持して移動する
        edge_constraint: True でエッジに拘束して移動する｡ surface_constraint が True なら無視する
    """
    if not edges:
        edges = cmds.filterExpand(cmds.ls(selection=True, flatten=True), sm=32) or []

    if not edges:
        return

    span = equalize_span

    edges_list = nu.get_all_polylines(edges)

    for i, edges in enumerate(edges_list):
        print(f"{i}/{len(edges_list)}")
        curve = nc.make_curve_from_edges(edges, n=span)
        vertices = nu.sort_vertices(nu.to_vtx(edges))
        nc.match_direction(curve, vertices)
        nc.fit_vertices_to_curve(vertices, curve, keep_ratio=False, multiplier=multiplier, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)
        cmds.delete(curve)

    print("finish")


class NN_ToolWindow(object):

    def __init__(self):
        self.window = window_name
        self.title = window_name
        self.size = (window_width, 80)

        cmds.selectPref(trackSelectionOrder=True)

        self.last_simplify_span = 4.0
        self.max_smooth = 100
        self.transform_options = ui.TransformOptions("NN_Simplify", constraint="surface", preserve_uv=True)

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

    def layout(self):
        with ui.column_layout():
            with ui.row_layout():
                ui.button(label="Simplify", c=self.onSimplify)
                self.simplify_slider = ui.float_slider(min=0, max=8, value=self.last_simplify_span, step=1,
                                                       dc=self.onUpdateSimplifySlider, cc=self.onChangeSimplifySlider, width=ui.button_width6)
                self.simplify_label = ui.text(label=self.last_simplify_span, width=ui.button_width2)

            with ui.row_layout():
                ui.button(label="Smooth", c=self.onSmooth)
                self.smooth_slider = ui.float_slider(min=0, max=self.max_smooth, value=self.max_smooth/2, step=1,
                                                     dc=self.onUpdateSmoothSlider, cc=self.onChangeSmoothSlider, width=ui.button_width6)
                self.smooth_label = ui.text(label=str(self.max_smooth/2), width=ui.button_width2)

            with ui.row_layout():
                ui.button(label="Equalize", c=self.onEqualize, dgc=self.onEqualizeReverse)
                self.equalize_slider = ui.float_slider(min=0.5, max=1.0, value=1.0, step=0.1,
                                                       dc=self.onUpdateEqualizeSlider, cc=self.onChangeEqualizeSlider, width=ui.button_width6)
                self.equalize_label = ui.text(label=1.0, width=ui.button_width2)

            with ui.row_layout():
                ui.header(label="Constraint")
                self.transform_options.constraint_check_box("surface", label="Surface", width=ui.width(2.5), height=ui.height(1))
                self.transform_options.constraint_check_box("edge", label="Edge", width=ui.width(2), height=ui.height(1))
                self.transform_options.preserve_uv_check_box(width=ui.width(3.5), height=ui.height(1))

    @nu.undo_chunk
    def onSimplify(self, *args):
        """ Simplify の実行 """
        selection = cmds.ls(sl=True)
        span = ui.get_value(self.simplify_slider)
        surface_constraint = self.transform_options.constraint == "surface"
        edge_constraint = self.transform_options.constraint == "edge"
        preserve_uv = self.transform_options.preserve_uv
        simplify_edges(edges=None, span=span, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)
        self.last_simplify_span = span
        cmds.select(selection)

    @nu.undo_chunk
    def onSmooth(self, *args):
        """ Smooth の実行 """
        selection = cmds.ls(sl=True)
        span = smooth_span
        smooth = ui.get_value(self.smooth_slider)
        surface_constraint = self.transform_options.constraint == "surface"
        edge_constraint = self.transform_options.constraint == "edge"
        preserve_uv = self.transform_options.preserve_uv
        smooth_edges(edges=None, span=span, smooth=smooth, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)
        cmds.select(selection)

    @nu.undo_chunk
    def onEqualize(self, *args):
        """ エッジ間隔の均一化 """
        selection = cmds.ls(sl=True)
        multiplier = ui.get_value(self.equalize_slider)
        surface_constraint = self.transform_options.constraint == "surface"
        edge_constraint = self.transform_options.constraint == "edge"
        preserve_uv = self.transform_options.preserve_uv
        equalize_edges(multiplier=multiplier, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)
        cmds.select(selection)

    @nu.undo_chunk
    def onEqualizeReverse(self, *args):
        """ エッジ間隔の均一化 """
        multiplier = ui.get_value(self.equalize_slider)
        surface_constraint = self.transform_options.constraint == "surface"
        edge_constraint = self.transform_options.constraint == "edge"
        preserve_uv = self.transform_options.preserve_uv
        equalize_edges(multiplier=1/multiplier, surface_constraint=surface_constraint, preserve_uv=preserve_uv, edge_constraint=edge_constraint)

    def updateLabel(self, *args):
        """ 現在のスライダーの値でラベルを更新 """
        v = ui.get_value(self.simplify_slider)
        v = round(v, 1)
        ui.set_value(self.simplify_label, value=v)

        v = ui.get_value(self.smooth_slider)
        v = round(v, 1)
        ui.set_value(self.smooth_label, value=v)

        v = ui.get_value(self.equalize_slider)
        v = round(v, 3)
        ui.set_value(self.equalize_label, value=v)

    def onUpdateSimplifySlider(self, *args):
        """ Simplify スライダーの変更 (ドラッグ中) """
        # Shift 押下時はきりの良い数値にする
        mods = cmds.getModifiers()

        if mods & 1:
            v = ui.get_value(self.simplify_slider)
            ui.set_value(self.simplify_slider, round(v, 0))

        self.updateLabel()

    def onChangeSimplifySlider(self, *args):
        """ Simplify スライダーの変更 (リリース時) """
        self.updateLabel()

    def onUpdateSmoothSlider(self, *args):
        """ Smooth スライダーの変更 (ドラッグ中) """
        # Shift 押下時はきりの良い数値にする
        mods = cmds.getModifiers()

        if mods & 1:
            v = ui.get_value(self.smooth_slider)
            ui.set_value(self.smooth_slider, round(v, 0))

        self.updateLabel()

    def onChangeSmoothSlider(self, *args):
        """ Smooth スライダーの変更 (リリース時) """
        self.updateLabel()

    def onUpdateEqualizeSlider(self, *args):
        """ Equalize スライダーの変更 (ドラッグ中) """
        # Shift 押下時はきりの良い数値にする
        mods = cmds.getModifiers()

        if mods & 1:
            v = ui.get_value(self.equalize_slider)
            ui.set_value(self.equalize_slider, round(v, 1))

        self.updateLabel()

    def onChangeEqualizeSlider(self, *args):
        """ Equalize スライダーの変更 (リリース時) """
        self.updateLabel()


def showNNToolWindow():
    NN_ToolWindow().create()


def main():
    showNNToolWindow()


if __name__ == "__main__":
    main()
