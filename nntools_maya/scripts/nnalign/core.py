"""頂点やエッジを座標値で揃えるツール｡

頂点選択時は全ての頂点の指定した成分の値が同一になる｡
エッジ選択時は各エッジ毎に成分の値を統一する｡
"""

import maya.cmds as cmds

import nnutil.ui as ui

window_name = "NN_Align"
window = None

# 設定を保存する optionVar の名前と初期値
option_space = ("NN_Align_space", "world")
option_constraint = ("NN_Align_constraint", "none")
option_preserve_uv = ("NN_Align_preserveUV", False)


def get_window():
    return window


def load_option(option):
    """optionVar から設定を読み込む.

    Args:
        option (tuple[str, str|bool]): optionVar の名前と、保存されていないときの初期値

    Returns:
        str|bool: 設定値。初期値と同じ型で返す
    """
    name, default = option

    if not cmds.optionVar(exists=name):
        return default

    return type(default)(cmds.optionVar(q=name))


def save_option(option, value):
    """設定を optionVar に保存する.

    Args:
        option (tuple[str, str|bool]): optionVar の名前と初期値
        value (str|bool): 保存する値
    """
    if isinstance(value, str):
        cmds.optionVar(stringValue=(option[0], value))

    else:
        cmds.optionVar(intValue=(option[0], int(value)))


def get_options():
    """保存されている設定を align_component のキーワード引数として取得する.

    Returns:
        dict: space, constraint, preserve_uv をキーとする辞書
    """
    return {
        "space": load_option(option_space),
        "constraint": load_option(option_constraint),
        "preserve_uv": load_option(option_preserve_uv),
    }


def align_component(axis="x", mode="min", space="world", constraint="none", preserve_uv=False):
    """選択コンポーネントの成分値を統一する｡

    Args:
        axis (str, optional): 値を統一する座標軸. Defaults to "x".
        mode (str, optional): 基準となる値. Defaults to "min".
        space (str, optional): 座標値を扱う空間｡ "world" か "object". Defaults to "world".
        constraint (str, optional): 移動時の拘束｡ "surface", "edge", "none" のいずれか. Defaults to "none".
        preserve_uv (bool, optional): True で UV を保持して移動する. Defaults to False.
    """
    is_world = space == "world"

    if cmds.selectMode(q=True, component=True):
        if cmds.selectType(q=True, polymeshVertex=True):
            vertices = cmds.ls(selection=True, flatten=True)
            current_coords = [cmds.pointPosition(vertex, world=is_world, local=not is_world) for vertex in vertices]
            new_coords = []

            if axis == "x":
                if mode == "min":
                    min_x = min(coord[0] for coord in current_coords)
                    new_coords = [(min_x, coord[1], coord[2]) for coord in current_coords]
                elif mode == "max":
                    max_x = max(coord[0] for coord in current_coords)
                    new_coords = [(max_x, coord[1], coord[2]) for coord in current_coords]
                elif mode == "avg":
                    avg_x = sum(coord[0] for coord in current_coords) / len(current_coords)
                    new_coords = [(avg_x, coord[1], coord[2]) for coord in current_coords]

            elif axis == "y":
                if mode == "min":
                    min_y = min(coord[1] for coord in current_coords)
                    new_coords = [(coord[0], min_y, coord[2]) for coord in current_coords]
                elif mode == "max":
                    max_y = max(coord[1] for coord in current_coords)
                    new_coords = [(coord[0], max_y, coord[2]) for coord in current_coords]
                elif mode == "avg":
                    avg_y = sum(coord[1] for coord in current_coords) / len(current_coords)
                    new_coords = [(coord[0], avg_y, coord[2]) for coord in current_coords]

            elif axis == "z":
                if mode == "min":
                    min_z = min(coord[2] for coord in current_coords)
                    new_coords = [(coord[0], coord[1], min_z) for coord in current_coords]
                elif mode == "max":
                    max_z = max(coord[2] for coord in current_coords)
                    new_coords = [(coord[0], coord[1], max_z) for coord in current_coords]
                elif mode == "avg":
                    avg_z = sum(coord[2] for coord in current_coords) / len(current_coords)
                    new_coords = [(coord[0], coord[1], avg_z) for coord in current_coords]

            for vertex, coord in zip(vertices, new_coords):
                cmds.move(coord[0], coord[1], coord[2], vertex, absolute=True, worldSpace=is_world, objectSpace=not is_world, xformConstraint=constraint, preserveUV=preserve_uv)

        if cmds.selectType(q=True, polymeshEdge=True):
            selections = cmds.ls(selection=True, flatten=True)
            for edge in selections:
                vertices = cmds.filterExpand(cmds.polyListComponentConversion(edge, fromEdge=True, toVertex=True), sm=31)
                current_coords = [cmds.pointPosition(vertex, world=is_world, local=not is_world) for vertex in vertices]
                new_coords = []

                if axis == "x":
                    if mode == "min":
                        min_x = min(coord[0] for coord in current_coords)
                        new_coords = [(min_x, coord[1], coord[2]) for coord in current_coords]
                    elif mode == "max":
                        max_x = max(coord[0] for coord in current_coords)
                        new_coords = [(max_x, coord[1], coord[2]) for coord in current_coords]
                    elif mode == "avg":
                        avg_x = sum(coord[0] for coord in current_coords) / len(current_coords)
                        new_coords = [(avg_x, coord[1], coord[2]) for coord in current_coords]

                elif axis == "y":
                    if mode == "min":
                        min_y = min(coord[1] for coord in current_coords)
                        new_coords = [(coord[0], min_y, coord[2]) for coord in current_coords]
                    elif mode == "max":
                        max_y = max(coord[1] for coord in current_coords)
                        new_coords = [(coord[0], max_y, coord[2]) for coord in current_coords]
                    elif mode == "avg":
                        avg_y = sum(coord[1] for coord in current_coords) / len(current_coords)
                        new_coords = [(coord[0], avg_y, coord[2]) for coord in current_coords]

                elif axis == "z":
                    if mode == "min":
                        min_z = min(coord[2] for coord in current_coords)
                        new_coords = [(coord[0], coord[1], min_z) for coord in current_coords]
                    elif mode == "max":
                        max_z = max(coord[2] for coord in current_coords)
                        new_coords = [(coord[0], coord[1], max_z) for coord in current_coords]
                    elif mode == "avg":
                        avg_z = sum(coord[2] for coord in current_coords) / len(current_coords)
                        new_coords = [(coord[0], coord[1], avg_z) for coord in current_coords]

                for vertex, coord in zip(vertices, new_coords):
                    cmds.move(coord[0], coord[1], coord[2], vertex, absolute=True, worldSpace=is_world, objectSpace=not is_world, xformConstraint=constraint, preserveUV=preserve_uv)


def align_x_min(*args):
    align_component(axis="x", mode="min", **get_options())


def align_x_max(*args):
    align_component(axis="x", mode="max", **get_options())


def align_x_avg(*args):
    align_component(axis="x", mode="avg", **get_options())


def align_y_min(*args):
    align_component(axis="y", mode="min", **get_options())


def align_y_max(*args):
    align_component(axis="y", mode="max", **get_options())


def align_y_avg(*args):
    align_component(axis="y", mode="avg", **get_options())


def align_z_min(*args):
    align_component(axis="z", mode="min", **get_options())


def align_z_max(*args):
    align_component(axis="z", mode="max", **get_options())


def align_z_avg(*args):
    align_component(axis="z", mode="avg", **get_options())


def create_ui():
    if cmds.window(window_name, exists=True):
        cmds.deleteUI(window_name, window=True)

    window = cmds.window(
        window_name,
        t=window_name,
        maximizeButton=False,
        minimizeButton=False,
        widthHeight=(10, 10),
        sizeable=False,
        resizeToFitChildren=True
    )

    with ui.column_layout():
        with ui.row_layout():
            ui.header(label='x')
            ui.button(label='min', c=align_x_min)
            ui.button(label='max', c=align_x_max)
            ui.button(label='avg', c=align_x_avg)

        with ui.row_layout():
            ui.header(label='y')
            ui.button(label='min', c=align_y_min)
            ui.button(label='max', c=align_y_max)
            ui.button(label='avg', c=align_y_avg)

        with ui.row_layout():
            ui.header(label='z')
            ui.button(label='min', c=align_z_min)
            ui.button(label='max', c=align_z_max)
            ui.button(label='avg', c=align_z_avg)

        option_width = ui.width(2) * 3 // 2
        space = load_option(option_space)

        with ui.row_layout():
            ui.header(label="Space")
            ui.radio_collection()
            ui.radio_button(label="World", width=option_width, height=ui.height(1), select=space == "world", onCommand=lambda *args: save_option(option_space, "world"))
            ui.radio_button(label="Object", width=option_width, height=ui.height(1), select=space == "object", onCommand=lambda *args: save_option(option_space, "object"))

        constraint = load_option(option_constraint)

        def on_change_constraint(name, value):
            """Constraint のチェックボックスのハンドラ。オンにしたら他方をオフにし、両方オフなら拘束なしとして保存する.

            Args:
                name (str): 操作されたチェックボックスの拘束名。"surface" か "edge"
                value (bool): 操作後のチェック状態
            """
            if value:
                ui.set_value(cb_edge if name == "surface" else cb_surface, False)

            save_option(option_constraint, name if value else "none")

        with ui.row_layout():
            ui.header(label="Constraint")
            cb_surface = ui.check_box(label="Surface", v=constraint == "surface", width=option_width, height=ui.height(1), cc=lambda value: on_change_constraint("surface", value))
            cb_edge = ui.check_box(label="Edge", v=constraint == "edge", width=option_width, height=ui.height(1), cc=lambda value: on_change_constraint("edge", value))

        with ui.row_layout():
            ui.header(label="")
            ui.check_box(label="Preserve UVs", v=load_option(option_preserve_uv), width=option_width * 2, height=ui.height(1), cc=lambda value: save_option(option_preserve_uv, value))

    cmds.showWindow(window)


def main():
    create_ui()


if __name__ == "__main__":
    main()
