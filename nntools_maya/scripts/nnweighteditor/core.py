"""ツールの概要."""
import contextlib
import decimal
import json
import math
import os
import re
import shutil
import tempfile

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as cmds
import maya.OpenMayaUI as omui

if int(cmds.about(version=True)) >= 2025:
    from shiboken6 import wrapInstance
    from PySide6.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox, QRadioButton, QButtonGroup, QMenu, QLabel, QApplication, QFrame, QLineEdit, QAbstractItemView, QStyledItemDelegate, QStyleOptionViewItem, QStyle, QDialog, QPlainTextEdit, QMessageBox, QSlider, QListWidget, QListWidgetItem
    from PySide6.QtCore import Qt, QSettings, QTimer, QEvent, QRectF, QPointF
    from PySide6.QtGui import QIntValidator, QDoubleValidator, QColor, QPen, QPainter, QPainterPath, QLinearGradient, QPolygonF
else:
    from shiboken2 import wrapInstance
    from PySide2.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox, QRadioButton, QButtonGroup, QMenu, QLabel, QApplication, QFrame, QLineEdit, QAbstractItemView, QStyledItemDelegate, QStyleOptionViewItem, QStyle, QDialog, QPlainTextEdit, QMessageBox, QSlider, QListWidget, QListWidgetItem
    from PySide2.QtCore import Qt, QSettings, QTimer, QEvent, QRectF, QPointF
    from PySide2.QtGui import QIntValidator, QDoubleValidator, QColor, QPen, QPainter, QPainterPath, QLinearGradient, QPolygonF

from maya.app.general.mayaMixin import MayaQWidgetBaseMixin

import nnutil.core as nu
import nnutil.decorator as deco
import plugin_util.snapshotState as ss


window_name = "NN_WeightEditor"

# UI の設定の保存先
settings_path = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Documents", "maya", "nntools", "nn_weighteditor.json")

# 編集モード
EDIT_SET = "set"
EDIT_ADD = "add"
EDIT_ADD_PERCENT = "add_percent"
EDIT_ROUND = "round"
EDIT_LEVELS = "levels"

# 正規化対象
NORMALIZE_ALL = "all"
NORMALIZE_PARENT = "parent"
NORMALIZE_CHILD = "child"
NORMALIZE_SPECIFIED = "specified"
NORMALIZE_NONE = "none"

# 丸める小数点以下の桁数の既定値
ROUND_DIGITS = 3

# この値未満のウェイトやウェイトの差は誤差とみなす
PRUNE_THRESHOLD = 0.000001

# Prune で残す最小のウェイトを表す小数点以下の桁数の既定値。6 なら 0.000001 未満を 0 にする
PRUNE_DIGITS = 6

# Limit で残すインフルエンス数の既定値
LIMIT_COUNT = 4

# 親・子の表の「微細なウェイト値を付与」で設定するウェイト。「微細ウェイトを残す」で残すウェイトの下限
TINY_WEIGHT = 0.001

# スプレッドシートのセルで、選択していても背景色を見せる行に True を入れるデータのロール
KEEP_BACKGROUND_ROLE = Qt.UserRole + 1

# 全頂点のウェイトが一致していれば True、平均値なら False を入れるデータのロール。ウェイトが空欄のセルには入れない
UNIFORM_ROLE = Qt.UserRole + 2

# セルに表示しているジョイントのフルパスを入れるデータのロール
JOINT_PATH_ROLE = Qt.UserRole + 3

# 頂点間のウェイトの差がこの値以下なら一致しているとみなす
UNIFORM_TOLERANCE = 0.0000001

# ソフト選択のカーブのプリセットで、曲線部分を折れ線にするときの分割数
CURVE_SEGMENTS = 16

# ソフト選択のカーブ設定ダイアログのスライダーの初期値。角丸のサイズ、1 側・0 側のイーズ範囲 (0.0 - 1.0)
DEFAULT_CURVE_SLIDER_VALUES = {"round_size": 0.5, "ease_one": 0.5, "ease_zero": 0.5}

# softSelect -softSelectFalloff の値
SOFT_SELECT_VOLUME = 0
SOFT_SELECT_SURFACE = 1
SOFT_SELECT_GLOBAL = 2
SOFT_SELECT_OBJECT = 3

# レベル補正の初期値。(入力の黒, ガンマ, 入力の白, 出力の黒, 出力の白)。この値ならウェイトは変わらない
DEFAULT_LEVELS = (0.0, 1.0, 1.0, 0.0, 1.0)

# レベル補正のガンマの範囲 (Photoshop と同じ)
LEVELS_MIN_GAMMA = 0.1
LEVELS_MAX_GAMMA = 9.99

# レベル補正の入力の黒と白の最小の間隔
LEVELS_MIN_RANGE = 0.01


def _get_skincluster(obj):
    """オブジェクトの skinCluster を取得する

    Args:
        obj (str): 対象のオブジェクト

    Returns:
        str: skinCluster 名。無ければ None
    """
    skinclusters = cmds.ls(cmds.listHistory(obj), type="skinCluster") or []

    return skinclusters[0] if skinclusters else None


def _to_transform(node):
    """シェイプならその親のトランスフォームを返す

    Args:
        node (str): ノードのロングネーム

    Returns:
        str: トランスフォームのロングネーム
    """
    if cmds.objectType(node, isAType="shape"):

        return cmds.listRelatives(node, parent=True, fullPath=True)[0]

    return node


def get_first_selected_object():
    """選択の先頭のオブジェクトを取得する

    Returns:
        str: オブジェクトのロングネーム。何も選択していなければ None
    """
    selections = cmds.ls(selection=True, long=True)

    if not selections:

        return None

    return _to_transform(cmds.ls(selections[0], objectsOnly=True, long=True)[0])


def get_selected_objects_and_vertices():
    """選択しているオブジェクトごとに、選択されている頂点を取得する

    Returns:
        list[tuple[str, list[int]]]: (オブジェクトのロングネーム, 頂点インデックスのリスト) を選択順に並べたもの。
            コンポーネントを選択していないオブジェクトの頂点は None
    """
    components_by_object = {}

    for selection in cmds.ls(selection=True, long=True):
        obj = _to_transform(cmds.ls(selection, objectsOnly=True, long=True)[0])
        components = components_by_object.setdefault(obj, [])

        if "." in selection:
            components.append(selection)

    result = []

    for obj, components in components_by_object.items():
        if not components:
            result.append((obj, None))
            continue

        # 変換できないコンポーネントだと空になり、cmds.ls に空のリストを渡すと全ノードが返るので避ける
        converted = cmds.polyListComponentConversion(components, toVertex=True) or []
        vertices = cmds.ls(converted, flatten=True) if converted else []
        result.append((obj, sorted(set(int(re.search(r"\[(\d+)\]$", vertex).group(1)) for vertex in vertices))))

    return result


def get_selected_targets():
    """表示と編集の対象にする、選択している skinCluster を持つメッシュと選択頂点を取得する

    頂点を選択しているメッシュが 1 つでもあれば、オブジェクトだけを選択しているメッシュは含めない。

    Returns:
        list[tuple[str, list[int]]]: (オブジェクトのロングネーム, 頂点インデックスのリスト) を選択順に並べたもの。
            頂点が None なら全頂点
    """
    targets = [(obj, vertex_indices) for obj, vertex_indices in get_selected_objects_and_vertices() if is_skinned_mesh(obj)]

    return [(obj, vertex_indices) for obj, vertex_indices in targets if vertex_indices] or targets


def get_edit_targets(targets=None):
    """get_selected_targets の対象を、全頂点の場合も頂点インデックスを並べて取得する

    Args:
        targets (list[tuple[str, list[int]]], optional): 取得済みの get_selected_targets の返り値。省略時は選択を取得する. Defaults to None.

    Returns:
        list[tuple[str, list[int]]]: (オブジェクトのロングネーム, 頂点インデックスのリスト) を選択順に並べたもの。頂点の無いものは含まない
    """
    if targets is None:
        targets = get_selected_targets()

    targets = [(obj, list(range(cmds.polyEvaluate(obj, vertex=True))) if vertex_indices is None else vertex_indices) for obj, vertex_indices in targets]

    return [(obj, vertex_indices) for obj, vertex_indices in targets if vertex_indices]


def get_soft_selection_weights():
    """ソフト選択で選択されている頂点ごとの影響度を取得する

    シンメトリで選択されている頂点も含める。両方にある頂点は大きい方の影響度を使う。

    Returns:
        dict[str, dict[int, float]]: オブジェクトのロングネームをキー、頂点インデックスと影響度 (0.0 - 1.0) の辞書を値とする辞書。
            ソフト選択が無効なら空
    """
    if not cmds.softSelect(q=True, softSelectEnabled=True):

        return {}

    rich_selection = om.MGlobal.getRichSelection()
    result = {}

    for slist in (rich_selection.getSelection(), rich_selection.getSymmetry()):
        for i in range(slist.length()):
            if not slist.getDependNode(i).hasFn(om.MFn.kDagNode):
                continue

            dp, comp = slist.getComponent(i)

            if comp.isNull() or comp.apiType() != om.MFn.kMeshVertComponent:
                continue

            fn_comp = om.MFnSingleIndexedComponent(comp)
            weights_by_vertex = result.setdefault(_to_transform(dp.fullPathName()), {})

            for j, vertex_index in enumerate(fn_comp.getElements()):
                weight = fn_comp.weight(j).influence if fn_comp.hasWeights else 1.0
                weights_by_vertex[vertex_index] = max(weight, weights_by_vertex.get(vertex_index, 0.0))

    return result


def _merge_soft_selection(vertex_indices, soft_weights):
    """選択頂点にソフト選択の頂点を加え、頂点ごとの影響度を求める

    Args:
        vertex_indices (list[int]): 選択頂点のインデックス
        soft_weights (dict[int, float]): ソフト選択の頂点インデックスと影響度。無ければ空

    Returns:
        tuple[list[int], list[float]]: (昇順に並べた頂点のインデックス, 頂点ごとの影響度)。ソフト選択に無い選択頂点の影響度は 1.0
    """
    merged = sorted(set(vertex_indices) | {i for i, weight in soft_weights.items() if weight > 0.0})

    return merged, [soft_weights.get(i, 1.0) for i in merged]


def _curve_string(points):
    """ソフト選択のカーブの点を softSelect -softSelectCurve の文字列にする. 点の間は線形補間する

    Args:
        points (list[tuple[float, float]]): (位置, 値) のリスト。位置 0.0 が選択の中心、1.0 がソフト選択の範囲の端

    Returns:
        str: "値,位置,補間" を並べた文字列
    """
    return ",".join("%.6g,%.6g,1" % (value, position) for position, value in points)


def linear_curve():
    """中心の 1.0 から端の 0.0 まで直線で下がるカーブを作る

    Returns:
        str: softSelect -softSelectCurve の文字列
    """
    return _curve_string([(0.0, 1.0), (1.0, 0.0)])


def sine_curve():
    """中心の 1.0 から端の 0.0 までサインカーブ (コサインの半周期) で下がるカーブを作る

    Returns:
        str: softSelect -softSelectCurve の文字列
    """
    positions = [i / CURVE_SEGMENTS for i in range(CURVE_SEGMENTS + 1)]

    return _curve_string([(p, 0.5 + 0.5 * math.cos(math.pi * p)) for p in positions])


def round_curve(size):
    """1.0 の平らな部分から端で 0.0 に落ちる箱型の、角を丸めたカーブを作る

    角は半径 size の円の 1/4 で丸める。円弧は位置 1.0 - size で 1.0 の平らな部分から始まり、右端 (位置 1.0) で値 1.0 - size の縦の線に接する。
    右端より外は 0.0 なので、値はそこで 0.0 に落ちる。size が 0 なら範囲内がすべて 1.0 の箱型、1 なら全体が円の 1/4 になる。

    Args:
        size (float): 角丸のサイズ (0.0 - 1.0)。円の半径

    Returns:
        str: softSelect -softSelectCurve の文字列
    """
    if size <= 0.0:

        return _curve_string([(0.0, 1.0), (1.0, 1.0)])

    points = [(1.0 - size + size * math.sin(t), 1.0 - size + size * math.cos(t)) for t in (math.pi / 2 * i / CURVE_SEGMENTS for i in range(CURVE_SEGMENTS + 1))]

    if points[0][0] > 0.0:
        points.insert(0, (0.0, 1.0))

    return _curve_string(points)


def ease_curve(one_range, zero_range):
    """中心の 1.0 側と端の 0.0 側をなめらかにし、間を直線でつないだカーブを作る

    1.0 側・0.0 側のイーズ範囲では傾きが 0 から直線部分の傾きまで一定の割合で変わる (2 次曲線)。
    範囲の合計が 1.0 を超える場合は、合計が 1.0 になるよう比率を保って縮める。

    Args:
        one_range (float): 1.0 側のイーズ範囲 (0.0 - 1.0)
        zero_range (float): 0.0 側のイーズ範囲 (0.0 - 1.0)

    Returns:
        str: softSelect -softSelectCurve の文字列
    """
    total = one_range + zero_range

    if total > 1.0:
        one_range /= total
        zero_range /= total

    # 直線部分の傾き。イーズ範囲では傾きが平均して半分になるので、その分だけ急にして合計の下がり幅を 1.0 にする
    slope = 2.0 / (2.0 - one_range - zero_range)

    def value_at(p):
        """位置 p でのカーブの値を求める

        Args:
            p (float): 位置 (0.0 - 1.0)

        Returns:
            float: カーブの値
        """
        if p < one_range:
            drop = slope * p * p / (2.0 * one_range)
        elif p <= 1.0 - zero_range:
            drop = slope * (p - one_range / 2.0)
        else:
            drop = 1.0 - slope * (1.0 - p) ** 2 / (2.0 * zero_range)

        return max(0.0, min(1.0, 1.0 - drop))

    # 浮動小数点の誤差でほぼ同じ位置の点が重ならないよう丸めてからまとめる
    positions = {0.0, 1.0}
    positions.update(round(one_range * i / CURVE_SEGMENTS, 6) for i in range(CURVE_SEGMENTS + 1))
    positions.update(round(1.0 - zero_range + zero_range * i / CURVE_SEGMENTS, 6) for i in range(CURVE_SEGMENTS + 1))

    return _curve_string([(p, value_at(p)) for p in sorted(positions)])


def _compile_pattern(pattern, case_sensitive):
    """正規表現をコンパイルする。入力途中などで不正な場合は無視する

    Args:
        pattern (str): 正規表現
        case_sensitive (bool): True なら大文字・小文字を区別する

    Returns:
        re.Pattern: コンパイルした正規表現。空か不正なら None
    """
    if not pattern:

        return None

    try:

        return re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)

    except re.error:

        return None


def is_skinned_mesh(obj):
    """skinCluster を持つメッシュなら True を返す

    Args:
        obj (str): 対象のオブジェクト

    Returns:
        bool: メッシュのシェイプと skinCluster を持っていれば True
    """
    return bool(cmds.listRelatives(obj, shapes=True, type="mesh")) and _get_skincluster(obj) is not None


def _get_bound_paths(obj):
    """メッシュの skinCluster のインフルエンスを取得する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム

    Returns:
        list[str]: インフルエンスのフルパス
    """
    return cmds.ls(cmds.skinCluster(_get_skincluster(obj), q=True, influence=True), long=True)


def is_influence_locked(influence):
    """インフルエンスのウェイトがロックされていれば True を返す

    ロックはインフルエンスの lockInfluenceWeights なので、そのインフルエンスを使うすべての skinCluster で共通になる。

    Args:
        influence (str): インフルエンス名

    Returns:
        bool: lockInfluenceWeights が有効なら True。アトリビュートが無ければ False
    """
    attr = influence + ".lockInfluenceWeights"

    return cmds.objExists(attr) and cmds.getAttr(attr)


def _add_influences(skincluster, influences):
    """skinCluster にインフルエンスをウェイト 0 で追加する. 既存のウェイトとシーンの選択は変えない

    skinCluster の addInfluence は追加したインフルエンスを選択するので、追加前の選択に戻す。

    Args:
        skincluster (str): インフルエンスを追加する skinCluster
        influences (list[str]): 追加するインフルエンス名
    """
    selection = cmds.ls(selection=True, long=True)
    cmds.skinCluster(skincluster, e=True, addInfluence=influences, weight=0)

    if selection:
        cmds.select(selection, replace=True)
    else:
        cmds.select(clear=True)


def set_influences_locked(influences, locked):
    """インフルエンスのウェイトのロックを設定する

    Args:
        influences (list[str]): インフルエンス名
        locked (bool): True ならロック、False なら解除
    """
    for influence in influences:
        attr = influence + ".lockInfluenceWeights"

        if cmds.objExists(attr):
            cmds.setAttr(attr, locked)


def _get_skin_function_set(obj):
    """メッシュのシェイプの DAG パスと skinCluster の関数セットを取得する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム

    Returns:
        tuple[om.MDagPath, oma.MFnSkinCluster]: (シェイプの DAG パス, skinCluster の関数セット)
    """
    slist = om.MSelectionList()
    slist.add(obj)
    slist.add(_get_skincluster(obj))
    dp_obj = slist.getDagPath(0)
    dp_obj.extendToShape()

    return dp_obj, oma.MFnSkinCluster(slist.getDependNode(1))


def get_average_weights(targets, edited_weights=None):
    """対象の全頂点での、インフルエンスごとのウェイトの平均値と、全頂点のウェイトが一致しているかを取得する

    一部のオブジェクトにしか無いインフルエンスは、持たないオブジェクトの頂点ではウェイトを 0 とする。

    Args:
        targets (list[tuple[str, list[int]]]): (メッシュのトランスフォーム, 平均を取る頂点のインデックス) のリスト。頂点が None なら全頂点
        edited_weights (dict[str, tuple[str, list[str], list[int], list[float]]], optional): メッシュのトランスフォームをキー、直前の edit_weights の返り値の書き込んだウェイトを値とする辞書。
            平均を取る頂点をすべて含んでいれば、シーンから読み直さずにこれから求める. Defaults to None.

    Returns:
        list[tuple[str, float, bool]]: (インフルエンス名, 平均ウェイト, 全頂点のウェイトの差が UNIFORM_TOLERANCE 以下なら True) のリスト。
            skinCluster を持つメッシュの頂点が無ければ空
    """
    all_stats = []

    for obj, vertex_indices in targets:
        stats = None
        edited = (edited_weights or {}).get(obj)

        if edited is not None:
            stats = _get_weight_stats_from_edited(obj, vertex_indices, edited)

        if stats is None:
            stats = _get_weight_stats(obj, vertex_indices)

        if stats[0] > 0:
            all_stats.append(stats)

    vertex_count = sum(count for count, _ in all_stats)
    result = []

    for influence in dict.fromkeys(influence for _, stats in all_stats for influence in stats):
        totals, minimums, maximums = zip(*[stats.get(influence, (0.0, 0.0, 0.0)) for _, stats in all_stats])
        result.append((influence, sum(totals) / vertex_count, max(maximums) - min(minimums) <= UNIFORM_TOLERANCE))

    return result


def _get_weight_stats(obj, vertex_indices):
    """インフルエンスごとのウェイトの合計・最小・最大を取得する

    Args:
        obj (str): メッシュのトランスフォーム
        vertex_indices (list[int]): 対象の頂点のインデックス。None なら全頂点

    Returns:
        tuple[int, dict[str, tuple[float, float, float]]]: (頂点数, インフルエンス名をキー、(合計, 最小, 最大) を値とする辞書)。
            メッシュでないか skinCluster が無いか頂点が無ければ (0, {})
    """
    if not is_skinned_mesh(obj):

        return 0, {}

    dp_obj, fn_skin = _get_skin_function_set(obj)

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)

    if vertex_indices is None:
        vertex_count = om.MFnMesh(dp_obj).numVertices
        fn_comp.setCompleteData(vertex_count)
    else:
        vertex_count = len(vertex_indices)
        fn_comp.addElements(vertex_indices)

    if vertex_count == 0:

        return 0, {}

    # 重みは頂点ごとに influenceObjects() の順で並んでいる
    weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
    weights = list(weights)
    influences = [dp.partialPathName() for dp in fn_skin.influenceObjects()]

    return vertex_count, _calculate_weight_stats(influences, weights)


def _calculate_weight_stats(influences, weights):
    """頂点ごとに並べたウェイトから、インフルエンスごとの合計・最小・最大を求める

    Args:
        influences (list[str]): influenceObjects() の順のインフルエンス名
        weights (list[float]): 頂点ごとに influences の順で並べたウェイト。1 頂点分以上

    Returns:
        dict[str, tuple[float, float, float]]: インフルエンス名をキー、(合計, 最小, 最大) を値とする辞書
    """
    influence_count = len(influences)
    result = {}

    for i, influence in enumerate(influences):
        column = weights[i::influence_count]
        result[influence] = (sum(column), min(column), max(column))

    return result


def _get_weight_stats_from_edited(obj, vertex_indices, edited):
    """edit_weights が書き込んだウェイトから _get_weight_stats と同じ値を求める. シーンからウェイトを読み直さない

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 対象の頂点のインデックス。None なら全頂点
        edited (tuple[str, list[str], list[int], list[float]]): edit_weights の返り値の書き込んだウェイト

    Returns:
        tuple[int, dict[str, tuple[float, float, float]]]: _get_weight_stats の返り値と同じ。対象の頂点に書き込んでいない頂点があれば None
    """
    _, influences, edited_vertices, weights = edited

    if vertex_indices is None:
        vertex_indices = range(cmds.polyEvaluate(obj, vertex=True))

    if not vertex_indices:

        return 0, {}

    # 選択頂点だけを編集した場合は、対象の頂点と同じ並びなのでそのまま使う
    if list(vertex_indices) != list(edited_vertices):
        influence_count = len(influences)
        position_by_vertex = {v: i for i, v in enumerate(edited_vertices)}

        if any(v not in position_by_vertex for v in vertex_indices):

            return None

        rows = []

        for v in vertex_indices:
            start = position_by_vertex[v] * influence_count
            rows.extend(weights[start:start + influence_count])

        weights = rows

    return len(vertex_indices), _calculate_weight_stats(influences, weights)


def get_influenced_vertices(obj, influences):
    """指定したインフルエンスのいずれかのウェイトが 0 でない頂点を取得する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        influences (list[str]): インフルエンス名。skinCluster のインフルエンスでないものは無視する

    Returns:
        list[int]: 頂点インデックスのリスト
    """
    dp_obj, fn_skin = _get_skin_function_set(obj)

    all_influences = [dp.partialPathName() for dp in fn_skin.influenceObjects()]
    columns = [i for i, influence in enumerate(all_influences) if influence in influences]

    if not columns:

        return []

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.setCompleteData(om.MFnMesh(dp_obj).numVertices)

    weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
    weights = list(weights)
    vertex_count = len(weights) // influence_count

    return [v for v in range(vertex_count) if any(weights[v * influence_count + c] != 0.0 for c in columns)]


def _find_vertices_by_weights(obj, vertex_indices, is_target):
    """指定した頂点のうち、ウェイトが条件を満たす頂点を取得する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 調べる頂点のインデックス
        is_target (function): 1 頂点分のウェイトのリストを受け取り、条件を満たせば True を返す関数

    Returns:
        list[int]: 条件を満たす頂点のインデックス
    """
    dp_obj, fn_skin = _get_skin_function_set(obj)
    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_indices)

    weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
    weights = list(weights)

    return [v for i, v in enumerate(fn_comp.getElements()) if is_target(weights[i * influence_count:(i + 1) * influence_count])]


def get_over_limit_vertices(obj, vertex_indices, max_count=LIMIT_COUNT):
    """指定した頂点のうち、ウェイトを持つインフルエンスの数が max_count を超えている頂点を取得する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 調べる頂点のインデックス
        max_count (int, optional): インフルエンス数の上限. Defaults to LIMIT_COUNT.

    Returns:
        list[int]: 上限を超えている頂点のインデックス
    """
    return _find_vertices_by_weights(obj, vertex_indices, lambda row: sum(1 for w in row if w != 0.0) > max_count)


def get_unnormalized_vertices(obj, vertex_indices):
    """指定した頂点のうち、ウェイトの合計が 1.0 でない頂点を取得する. PRUNE_THRESHOLD 未満のずれは誤差とみなす

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 調べる頂点のインデックス

    Returns:
        list[int]: 正規化されていない頂点のインデックス
    """
    return _find_vertices_by_weights(obj, vertex_indices, lambda row: abs(sum(row) - 1.0) >= PRUNE_THRESHOLD)


def _get_ancestor_joints(node):
    """祖先のジョイントを親に近い順に取得する。間にジョイント以外のノードがあっても辿る

    Args:
        node (str): ノード名

    Returns:
        list[str]: 祖先のジョイントのフルパス
    """
    ancestors = []
    parents = cmds.listRelatives(node, parent=True, fullPath=True)

    while parents:
        if cmds.objectType(parents[0]) == "joint":
            ancestors.append(parents[0])

        parents = cmds.listRelatives(parents[0], parent=True, fullPath=True)

    return ancestors


def _get_child_joints(node):
    """子のジョイントを取得する。間にジョイント以外のノードがあれば、その下で最初に見つかるジョイントを子とする

    Args:
        node (str): ノード名

    Returns:
        list[str]: 子のジョイントのフルパス
    """
    joints = []

    for child in cmds.listRelatives(node, children=True, type="transform", fullPath=True) or []:
        if cmds.objectType(child) == "joint":
            joints.append(child)
        else:
            joints.extend(_get_child_joints(child))

    return joints


def _ask_full_weight_destination(influence, bound_influences):
    """インフルエンスのウェイトが 100% の頂点のウェイトの移し先をダイアログでユーザーに選ばせる

    選択肢は親（最も近い祖先のジョイント）、バインド内最上位（バインド済みインフルエンスのうち最もルートに近いもの）、
    バインド外最上位（バインド済みインフルエンスのすべての祖先のジョイントのうち最もルートに近いもの）。
    最上位は influence の直接の祖先を優先し、直接の祖先に候補が無い場合だけ全体から選ぶ。
    influence 自身になる選択肢と、バインド内最上位と一致するバインド外最上位は出さない。

    Args:
        influence (str): ウェイトが 100% のインフルエンス
        bound_influences (list[str]): skinCluster のインフルエンス

    Returns:
        str: 選ばれた移し先のジョイント。キャンセルなら None
    """
    def root_most(paths):
        """最もルートに近いノードを返す。深さが同じならフルパスの文字列順で先のもの

        Args:
            paths (list[str]): ノードのフルパス

        Returns:
            str: 最もルートに近いノード。paths が空なら None
        """
        return min(paths, key=lambda path: (path.count("|"), path)) if paths else None

    influence_path = cmds.ls(influence, long=True)[0]
    influence_ancestors = _get_ancestor_joints(influence_path)
    choices = []

    if influence_ancestors:
        choices.append(("親 (%s)", influence_ancestors[0]))

    bound_paths = cmds.ls(bound_influences, long=True)
    other_bound_paths = [path for path in bound_paths if path != influence_path]
    top_bound = root_most([path for path in other_bound_paths if path in influence_ancestors]) or root_most(other_bound_paths)

    if top_bound:
        choices.append(("バインド内最上位 (%s)", top_bound))

    all_ancestors = set(ancestor for path in bound_paths for ancestor in _get_ancestor_joints(path))
    top_unbound = root_most(influence_ancestors) or root_most(list(all_ancestors))

    if top_unbound and top_unbound != top_bound:
        choices.append(("バインド外最上位 (%s)", top_unbound))

    cancel_label = "キャンセル"
    labels = {label % cmds.ls(path)[0]: path for label, path in choices}
    message = "ウェイトが %s 100%% の頂点があります。どのジョイントにウェイトを移しますか?" % influence
    result = cmds.confirmDialog(title="非選択頂点を0にする", message=message, button=list(labels) + [cancel_label], cancelButton=cancel_label, dismissString=cancel_label)

    return labels.get(result)


def zero_weights_on_unselected_vertices(influences):
    """選択頂点が所属するオブジェクトの選択されていない頂点で、指定したインフルエンスのウェイトを 0 にする

    危険な操作なので、インフルエンスごとにウェイトを消去する頂点数を示して確認する。
    消去する頂点が無ければその旨を伝えてそのインフルエンスは処理しない。
    0 にした分は skinPercent の正規化で他のインフルエンスに配分される。
    インフルエンスのウェイトが 100% の頂点は配分先が無いため、ダイアログで選ばれたジョイントへ移す。
    移し先が skinCluster のインフルエンスでなければ追加する。
    ダイアログをすべて終えてからウェイトを変更するので、いいえ・キャンセルを選ぶと何も変更しない。
    skinCluster を持つメッシュでないもの、指定したインフルエンスを持たないものは処理しない。

    Args:
        influences (list[str]): ウェイトを 0 にするインフルエンス名

    Returns:
        bool: 指定したインフルエンスを持つオブジェクトが 1 つでもあれば True、いいえ・キャンセルを選んだら None
    """
    vertices = cmds.filterExpand(cmds.ls(selection=True), selectionMask=31, expand=True, fullPath=True) or []

    selected_indices_by_object = {}

    for vertex in vertices:
        node, index = re.match(r"(.+)\.vtx\[(\d+)\]$", vertex).groups()
        selected_indices_by_object.setdefault(_to_transform(node), set()).add(int(index))

    # (skinCluster, 0 にする頂点, 0 にするインフルエンス, [(移し先, 移す頂点)])
    plans = []
    found = False

    for obj, selected_indices in selected_indices_by_object.items():
        if not is_skinned_mesh(obj):
            continue

        dp_obj, fn_skin = _get_skin_function_set(obj)
        bound_influences = [dp.partialPathName() for dp in fn_skin.influenceObjects()]
        target_influences = [influence for influence in bound_influences if influence in influences]

        if not target_influences:
            continue

        fn_comp = om.MFnSingleIndexedComponent()
        vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
        vertex_count = om.MFnMesh(dp_obj).numVertices
        fn_comp.setCompleteData(vertex_count)

        weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
        weights = list(weights)
        unselected_indices = [v for v in range(vertex_count) if v not in selected_indices]

        clear_influences = []
        moves = []

        for influence in target_influences:
            column = bound_influences.index(influence)
            weighted_indices = [v for v in unselected_indices if weights[v * influence_count + column] != 0.0]

            if not weighted_indices:
                cmds.confirmDialog(title="非選択頂点を0にする", message="選択頂点以外に %s のウェイトを持つ頂点はありません" % influence, button=["OK"])
                continue

            result = cmds.confirmDialog(
                title="非選択頂点を0にする",
                message="%d点の頂点から %s のウェイトを消去します" % (len(weighted_indices), influence),
                button=["はい", "いいえ"],
                defaultButton="いいえ",
                cancelButton="いいえ",
                dismissString="いいえ"
                )

            if result != "はい":

                return None

            clear_influences.append(influence)
            full_weight_indices = [v for v in weighted_indices if weights[v * influence_count + column] == 1.0]

            if not full_weight_indices:
                continue

            destination = _ask_full_weight_destination(influence, bound_influences)

            if destination is None:

                return None

            moves.append((destination, ["%s.vtx[%d]" % (obj, v) for v in full_weight_indices]))

        if clear_influences:
            unselected = ["%s.vtx[%d]" % (obj, v) for v in unselected_indices]
            plans.append((fn_skin.name(), unselected, clear_influences, moves))

        found = True

    for skincluster, unselected, target_influences, moves in plans:
        current_influences = cmds.ls(cmds.skinCluster(skincluster, q=True, influence=True), long=True)

        for destination, full_weight_vertices in moves:
            if destination not in current_influences:
                cmds.skinCluster(skincluster, e=True, addInfluence=destination, weight=0)
                current_influences.append(destination)

            # 正規化で 100% だったインフルエンスは 0 になる
            cmds.skinPercent(skincluster, full_weight_vertices, transformValue=[(destination, 1.0)])

        if unselected:
            cmds.skinPercent(skincluster, unselected, transformValue=[(influence, 0.0) for influence in target_influences])

    return found


def _set_weights(dp_obj, fn_skin, vtx_comp, influence_indices, weights, undoable=True):
    """ウェイトを正規化せずにそのまま設定する. snapshotState プラグインの undoableSetWeights で Undo できるようにする.

    ウェイトはこのモジュールで正規化済みなので、skinCluster の正規化が Interactive でも設定の間だけ None にする。
    Interactive のままだと浮動小数点の誤差で合計がわずかに 1.0 からずれただけで Maya が正規化し直して警告を出す。

    Args:
        dp_obj (om.MDagPath): メッシュのシェイプの DAG パス
        fn_skin (oma.MFnSkinCluster): skinCluster の関数セット
        vtx_comp (om.MObject): 設定する頂点のコンポーネント
        influence_indices (om.MIntArray): インフルエンスの influenceObjects() での並び順の番号。weights の列の順。
            setWeights は論理インデックスではなくこの番号を受け取るので、論理インデックスが連続していない skinCluster では両者が食い違う
        weights (list[float]): 頂点ごとに influence_indices の順で並べたウェイト
        undoable (bool, optional): False なら undoableSetWeights を使わず、Undo できない書き込みにする. Defaults to True.
    """
    normalize_attr = fn_skin.name() + ".normalizeWeights"
    normalize_mode = cmds.getAttr(normalize_attr)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, 0)

    if undoable:
        ss.set_weights(dp_obj, fn_skin, vtx_comp, influence_indices, om.MDoubleArray(weights))
    else:
        fn_skin.setWeights(dp_obj, vtx_comp, influence_indices, om.MDoubleArray(weights), normalize=False)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, normalize_mode)


def _edit_target_value(weight, mode, value, round_digits):
    """編集モードに従って編集対象インフルエンスの新しいウェイトを求める

    Args:
        weight (float): 現在のウェイト
        mode (str): 編集モード。EDIT_SET / EDIT_ADD / EDIT_ADD_PERCENT / EDIT_ROUND / EDIT_LEVELS
        value (float | tuple[float, float, float, float, float]): 設定・加算する値。Add% では現在のウェイトに対する割合。Round では使わない。
            Levels では DEFAULT_LEVELS と同じ並びのレベル補正の値
        round_digits (int): Round で丸める小数点以下の桁数

    Returns:
        float: 0.0 - 1.0 に収めた新しいウェイト
    """
    if mode == EDIT_SET:
        new_weight = value
    elif mode == EDIT_ADD:
        new_weight = weight + value
    elif mode == EDIT_ROUND:
        new_weight = _round_half_up(weight, round_digits)
    elif mode == EDIT_LEVELS:
        new_weight = apply_levels(weight, value)
    else:
        new_weight = weight * (1.0 + value)

    return max(0.0, min(1.0, new_weight))


def apply_levels(weight, levels):
    """Photoshop のレベル補正と同じ式でウェイトを変換する

    入力の黒以下は 0、入力の白以上は 1 として間を伸ばし、ガンマをかけてから出力の黒 - 白の範囲に収める。

    Args:
        weight (float): 変換するウェイト
        levels (tuple[float, float, float, float, float]): DEFAULT_LEVELS と同じ並びの (入力の黒, ガンマ, 入力の白, 出力の黒, 出力の白)

    Returns:
        float: 変換したウェイト
    """
    in_black, gamma, in_white, out_black, out_white = levels
    x = min(max((weight - in_black) / (in_white - in_black), 0.0), 1.0) ** (1.0 / gamma)

    return out_black + (out_white - out_black) * x


def _round_half_up(value, digits):
    """小数点以下 digits 桁に四捨五入する

    組み込みの round は偶数丸めなので使わない。

    Args:
        value (float): 丸める値
        digits (int): 残す小数点以下の桁数

    Returns:
        float: 四捨五入した値
    """
    # 2 進数の誤差で 0.015 が 0.01499... と扱われないよう、表示どおりの 10 進数にしてから丸める
    quantum = decimal.Decimal(1).scaleb(-digits)

    return float(decimal.Decimal(repr(value)).quantize(quantum, rounding=decimal.ROUND_HALF_UP))


def _round_weights(row, normalize, locked_columns, digits):
    """1 頂点分のウェイトを小数点以下 digits 桁に四捨五入する

    ロックされているインフルエンスのウェイトは変えない。

    Args:
        row (list[float]): 1 頂点分のウェイト
        normalize (bool): True なら丸めで生じた合計の 1.0 とのずれを最大のウェイトに足す
        locked_columns (set[int]): ロックされているインフルエンスの列
        digits (int): 残す小数点以下の桁数

    Returns:
        list[float]: 丸めたウェイト
    """
    row = [w if c in locked_columns else _round_half_up(w, digits) for c, w in enumerate(row)]
    unlocked_columns = [c for c in range(len(row)) if c not in locked_columns]

    if normalize and unlocked_columns:
        largest = max(unlocked_columns, key=lambda c: row[c])
        adjusted = row[largest] + 1.0 - sum(row)

        # ロックされたウェイトが丸められていなければ、ずれも丸めた桁に収まらない
        if sum(row[c] for c in locked_columns) == 0.0:
            adjusted = _round_half_up(adjusted, digits)

        row[largest] = adjusted

    return row


def _keep_tiny_weights(row, kept_columns, payer_groups):
    """1 頂点分のウェイトのうち、残す列で TINY_WEIGHT を下回っているものを TINY_WEIGHT まで引き上げる. row を直接書き換える

    引き上げた分は payer_groups の列から引き、合計を変えない。引く列も、残す列なら TINY_WEIGHT、それ以外は 0 までしか減らさない。
    引ける分が足りなければ、合計を変えないことを優先して引ける分だけ引き上げる。

    Args:
        row (list[float]): 1 頂点分のウェイト
        kept_columns (set[int]): TINY_WEIGHT を下回らせない列
        payer_groups (list[list[int]]): 引き上げた分を引く列のグループ。先頭のグループから順に、グループ内では引ける量の比率で引く。
            None なら引かずに引き上げるだけにする
    """
    shortages = {c: TINY_WEIGHT - row[c] for c in kept_columns if row[c] < TINY_WEIGHT}

    if not shortages:

        return

    total = sum(shortages.values())
    remaining = 0.0 if payer_groups is None else total

    for columns in payer_groups or []:
        capacities = {c: row[c] - (TINY_WEIGHT if c in kept_columns else 0.0) for c in columns}
        capacities = {c: capacity for c, capacity in capacities.items() if capacity > 0.0}

        if not capacities:
            continue

        capacity_sum = sum(capacities.values())
        taken = min(remaining, capacity_sum)

        for c, capacity in capacities.items():
            row[c] -= capacity * taken / capacity_sum

        remaining -= taken

        if remaining <= 0.0:
            break

    for c, shortage in shortages.items():
        row[c] = TINY_WEIGHT if remaining <= 0.0 else row[c] + shortage * (1.0 - remaining / total)


def _find_joints(name):
    """入力された名前に一致するジョイントを探す

    Args:
        name (str): ジョイント名。入力途中などで不正な名前でもよい

    Returns:
        list[str]: ジョイントのフルパス。空か不正な名前なら空
    """
    if not name:

        return []

    try:

        return cmds.ls(name, type="joint", long=True)

    except RuntimeError:
        # 末尾が : の名前や空白を含む名前など、ノード名として解釈できない

        return []


def _get_normalize_partners(influence_paths, bound_paths, normalize_mode, normalize_joint):
    """正規化対象が親のみ・子のみ・指定のときに、各インフルエンスが増減分をやり取りする相手を求める

    相手がいないインフルエンスは警告を出して省く。

    Args:
        influence_paths (list[str]): 編集するインフルエンスのフルパス
        bound_paths (list[str]): skinCluster のインフルエンスのフルパス
        normalize_mode (str): 正規化対象。NORMALIZE_PARENT / NORMALIZE_CHILD / NORMALIZE_SPECIFIED
        normalize_joint (str): NORMALIZE_SPECIFIED で相手にするジョイント名

    Returns:
        dict[str, list[str]]: インフルエンスのフルパスをキー、相手のジョイントのフルパスのリストを値とする辞書。子のみ以外の相手は 1 つ
    """
    partners_by_influence = {}

    if normalize_mode == NORMALIZE_SPECIFIED:
        specified_joints = _find_joints(normalize_joint)

        if len(specified_joints) != 1:
            cmds.warning("正規化対象に指定したジョイントが%sため編集しません: %s" % ("複数ある" if specified_joints else "見つからない", normalize_joint))

            return {}

        if specified_joints[0] not in bound_paths:
            cmds.warning("正規化対象に指定した %s がバインドされていないため編集しません" % specified_joints[0])

            return {}

    for path in influence_paths:
        if normalize_mode == NORMALIZE_CHILD:
            partners = [child for child in _get_child_joints(path) if child in bound_paths and not is_influence_locked(child)]

            if not partners:
                cmds.warning("%s にバインド済みでロックされていない子のジョイントが無いため編集しません" % path)
                continue

        elif normalize_mode == NORMALIZE_SPECIFIED:
            partners = specified_joints

            if path == partners[0]:
                cmds.warning("%s は正規化対象に指定したジョイント自身のため編集しません" % path)
                continue

            if is_influence_locked(partners[0]):
                cmds.warning("正規化対象に指定した %s がロックされているため編集しません" % partners[0])
                continue

        else:
            partners = _get_ancestor_joints(path)[:1]

            if not partners:
                cmds.warning("%s に親のジョイントが無いため編集しません" % path)
                continue

            if partners[0] not in bound_paths:
                cmds.warning("%s の親 %s がバインドされていないため編集しません" % (path, partners[0]))
                continue

            if is_influence_locked(partners[0]):
                cmds.warning("%s の親 %s がロックされているため編集しません" % (path, partners[0]))
                continue

        partners_by_influence[path] = partners

    return partners_by_influence


def edit_weights(obj, vertex_indices, influences, mode, value, normalize_mode, round_weights, normalize_joint=None, blend_ratios=None, base_weights=None, undoable=True, round_digits=ROUND_DIGITS, keep_tiny_weights=False):
    """指定した頂点で指定したインフルエンスのウェイトを編集する

    インフルエンスが複数なら同じ操作をそれぞれに行ってから正規化する。
    正規化対象が全部なら、編集対象の合計が 1.0 以上の場合は編集対象だけで 1.0 になるよう割り、
    1.0 未満の場合は残りを編集対象以外に現在の比率で配分する。
    正規化対象が親のみなら、増減分を各インフルエンスの親（最も近い祖先のジョイント）とやり取りし、親のウェイトが 0 になったらそれ以上増やさない。
    正規化対象が指定なら、親の代わりに normalize_joint とやり取りする。
    正規化対象が子のみなら、skinCluster にあってロックされていない子のジョイントと、子の現在のウェイトの比率でやり取りする。
    子のウェイトの合計が 0 になったらそれ以上増やさない。減らすときに相手の子が複数あってウェイトがすべて 0 なら、配分先が決まらないので編集しない。
    skinCluster に無いインフルエンスは追加する。やり取りする相手の親・子・normalize_joint は追加せず、skinCluster に無ければそのインフルエンスを編集しない。
    ロックされているインフルエンスは編集せず、正規化でもウェイトを変えない。正規化対象が全部なら、1.0 からロックされたウェイトを引いた残りで配分する。
    親のみで親がロックされているインフルエンス、指定で normalize_joint がロックされているインフルエンスは編集しない。
    blend_ratios を指定すると、正規化・丸めまで済ませた編集後のウェイトと編集前のウェイトを頂点ごとにその比率で混ぜる。
    base_weights を指定すると、現在のウェイトの代わりにそのウェイトを編集前のウェイトとして編集する。
    keep_tiny_weights が True なら、編集前に 0 でなかったウェイトは編集対象も含めて TINY_WEIGHT を下回らせない。
    編集前のウェイトが PRUNE_THRESHOLD 未満なら 0 とみなす。ロックされたウェイトが大きく合計 1.0 と両立できない頂点では、合計を優先する。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 編集する頂点のインデックス
        influences (list[str]): 編集するインフルエンス名
        mode (str): 編集モード。EDIT_SET / EDIT_ADD / EDIT_ADD_PERCENT / EDIT_ROUND / EDIT_LEVELS
        value (float | tuple[float, float, float, float, float]): 設定・加算する値。EDIT_LEVELS では DEFAULT_LEVELS と同じ並びのレベル補正の値
        normalize_mode (str): 正規化対象。NORMALIZE_ALL / NORMALIZE_PARENT / NORMALIZE_CHILD / NORMALIZE_SPECIFIED / NORMALIZE_NONE
        round_weights (bool): True なら編集後に全インフルエンスのウェイトを丸める
        normalize_joint (str, optional): 正規化対象が指定のときにウェイトをやり取りするジョイント名. Defaults to None.
        blend_ratios (list[float], optional): vertex_indices の順に並べた、編集後のウェイトを適用する比率 (0.0 - 1.0)。省略時はすべて 1.0. Defaults to None.
        base_weights (tuple[list[str], om.MDoubleArray], optional): 編集前のウェイトとして使う _backup_weights の返り値。省略時は現在のウェイト. Defaults to None.
        undoable (bool, optional): False なら Undo できない書き込みにする. Defaults to True.
        round_digits (int, optional): Round と編集後の丸めで残す小数点以下の桁数. Defaults to ROUND_DIGITS.
        keep_tiny_weights (bool, optional): True なら 0 でなかったウェイトを TINY_WEIGHT 未満にしない. Defaults to False.

    Returns:
        tuple[bool, bool, tuple[str, list[str], list[int], list[float]]]: (やり取りする相手のウェイトが足りずに増やせなかった頂点があれば True,
            複数の子のウェイトがすべて 0 で減らせなかった頂点があれば True,
            書き込んだウェイト (obj, influenceObjects() の順のインフルエンス名, vertex_indices, 頂点ごとにインフルエンスの順で並べたウェイト))。
            何も書き込まなければ書き込んだウェイトは None
    """
    skincluster = _get_skincluster(obj)
    influence_paths = [path for path in cmds.ls(influences, long=True) if not is_influence_locked(path)]
    bound_paths = cmds.ls(cmds.skinCluster(skincluster, q=True, influence=True), long=True)
    uses_partners = normalize_mode in (NORMALIZE_PARENT, NORMALIZE_CHILD, NORMALIZE_SPECIFIED)
    partners_by_influence = {}

    if uses_partners:
        partners_by_influence = _get_normalize_partners(influence_paths, bound_paths, normalize_mode, normalize_joint)
        influence_paths = list(partners_by_influence)

    if not influence_paths:

        return False, False, None

    missing = [path for path in influence_paths if path not in bound_paths]

    if missing:
        _add_influences(skincluster, missing)

    dp_obj, fn_skin = _get_skin_function_set(obj)
    influence_dps = fn_skin.influenceObjects()
    column_by_path = {dp.fullPathName(): i for i, dp in enumerate(influence_dps)}
    target_columns = [column_by_path[path] for path in influence_paths]
    partner_columns = {column_by_path[path]: [column_by_path[partner] for partner in partners] for path, partners in partners_by_influence.items()}

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_indices)

    if base_weights is None:
        weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
        weights = list(weights)
    else:
        influence_count = len(influence_dps)
        weights = _backup_rows(base_weights, column_by_path, influence_count, vertex_indices)

    locked_columns = {i for i, dp in enumerate(influence_dps) if is_influence_locked(dp.fullPathName())}
    other_columns = [c for c in range(influence_count) if c not in target_columns and c not in locked_columns]
    exchange_columns = sorted({p for columns in partner_columns.values() for p in columns})
    kept_columns = set()
    limited = False
    undistributed = False

    for v in range(len(vertex_indices)):
        start = v * influence_count
        row = weights[start:start + influence_count]
        new_values = {c: _edit_target_value(row[c], mode, value, round_digits) for c in target_columns}

        if keep_tiny_weights:
            kept_columns = {c for c, w in enumerate(row) if w >= PRUNE_THRESHOLD and c not in locked_columns}

            # 全部では編集対象の比率を保つため、配分を終えてから引き上げる
            if normalize_mode != NORMALIZE_ALL:
                new_values = {c: max(new_value, TINY_WEIGHT) if c in kept_columns else new_value for c, new_value in new_values.items()}

        if normalize_mode == NORMALIZE_ALL:
            target_sum = sum(new_values.values())
            other_sum = sum(map(row.__getitem__, other_columns))
            available = 1.0 - sum(map(row.__getitem__, locked_columns))

            # ロックされたウェイトだけで 1.0 に達していれば配分できる分が無い
            if available <= 0.0:
                continue

            # 列ごとに編集対象かロックかを判定するより、全列をまとめて作ってから編集対象とロックの列を上書きする方が速い
            if target_sum >= available or other_sum == 0.0:
                # 編集対象以外に配分できないので編集対象だけで残りを埋める
                if target_sum == 0.0:
                    continue

                scale = available / target_sum
                new_row = [0.0] * influence_count

                for c, new_value in new_values.items():
                    new_row[c] = new_value * scale
            else:
                scale = (available - target_sum) / other_sum
                new_row = [w * scale for w in row]

                for c, new_value in new_values.items():
                    new_row[c] = new_value

            for c in locked_columns:
                new_row[c] = row[c]

            row = new_row

        elif uses_partners:
            skipped_count = 0

            for c in target_columns:
                columns = partner_columns[c]
                partner_sum = sum(row[p] for p in columns)
                delta = new_values[c] - row[c]
                available = partner_sum

                if keep_tiny_weights:
                    available = sum(max(0.0, row[p] - TINY_WEIGHT) if p in kept_columns else row[p] for p in columns)

                if delta > available:
                    # 浮動小数点の誤差による不足は、足りなかったとはみなさない
                    limited = limited or delta - available >= PRUNE_THRESHOLD
                    delta = available

                if len(columns) > 1 and delta < 0.0 and partner_sum == 0.0:
                    undistributed = True
                    skipped_count += 1
                    continue

                row[c] += delta

                if len(columns) == 1:
                    row[columns[0]] -= delta
                elif partner_sum > 0.0:
                    scale = (partner_sum - delta) / partner_sum

                    for p in columns:
                        row[p] *= scale

                    _keep_tiny_weights(row, kept_columns.intersection(columns), [columns])

            # 編集しなかった頂点は丸めもしない
            if skipped_count == len(target_columns):
                continue

        else:
            for c in target_columns:
                row[c] = new_values[c]

        if round_weights:
            row = _round_weights(row, normalize_mode != NORMALIZE_NONE, locked_columns, round_digits)

        if blend_ratios is not None:
            ratio = blend_ratios[v]
            row = [original + (edited - original) * ratio for original, edited in zip(weights[start:start + influence_count], row)]

        if keep_tiny_weights:
            if normalize_mode == NORMALIZE_NONE:
                payer_groups = None
            elif round_weights:
                # 丸めた桁に収まらない列を増やさないよう、大きい列から 1 つずつ引く
                payer_groups = [[c] for columns in (other_columns, target_columns) for c in sorted(columns, key=lambda c: -row[c])]
            else:
                payer_groups = [exchange_columns if uses_partners else other_columns, target_columns]

            _keep_tiny_weights(row, kept_columns, payer_groups)

        weights[start:start + influence_count] = row

    influence_indices = om.MIntArray(range(len(influence_dps)))

    _set_weights(dp_obj, fn_skin, vtx_comp, influence_indices, weights, undoable)

    return limited, undistributed, (obj, [dp.partialPathName() for dp in influence_dps], vertex_indices, weights)


def _modify_vertex_weights(obj, vertex_indices, modify):
    """指定した頂点のウェイトを 1 頂点ずつ関数で書き換える

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 書き換える頂点のインデックス
        modify (function): 1 頂点分のウェイトのリストと、ロックされているインフルエンスの列の集合を受け取り、書き換えたリストを返す関数
    """
    dp_obj, fn_skin = _get_skin_function_set(obj)
    influence_dps = fn_skin.influenceObjects()
    locked_columns = {i for i, dp in enumerate(influence_dps) if is_influence_locked(dp.fullPathName())}

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_indices)

    weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
    weights = list(weights)

    for start in range(0, len(weights), influence_count):
        weights[start:start + influence_count] = modify(weights[start:start + influence_count], locked_columns)

    influence_indices = om.MIntArray(range(len(influence_dps)))

    _set_weights(dp_obj, fn_skin, vtx_comp, influence_indices, weights)


def _normalize_row(row, locked_columns):
    """1 頂点分のウェイトを合計が 1.0 になるよう割る。合計が 0 ならそのまま

    ロックされているインフルエンスのウェイトは変えず、残りを 1.0 からロックされたウェイトを引いた値に合わせる。

    Args:
        row (list[float]): 1 頂点分のウェイト
        locked_columns (set[int]): ロックされているインフルエンスの列

    Returns:
        list[float]: 正規化したウェイト
    """
    total = sum(w for c, w in enumerate(row) if c not in locked_columns)

    if total == 0.0:

        return row

    scale = max(0.0, 1.0 - sum(row[c] for c in locked_columns)) / total

    return [w if c in locked_columns else w * scale for c, w in enumerate(row)]


def _normalize_reduced_row(row, reduced, locked_columns):
    """一部のウェイトを 0 にした 1 頂点分のウェイトを正規化する. ロックされていないウェイトが残らず配分先が無ければ、0 にする前のウェイトを返す

    Args:
        row (list[float]): 0 にする前のウェイト
        reduced (list[float]): 一部を 0 にしたウェイト
        locked_columns (set[int]): ロックされているインフルエンスの列

    Returns:
        list[float]: 正規化したウェイト
    """
    # 0 にした分が誤差程度なら、配分先が無くても 0 にしてよい
    if not any(w for c, w in enumerate(reduced) if c not in locked_columns) and sum(row) - sum(reduced) >= PRUNE_THRESHOLD:

        return row

    return _normalize_row(reduced, locked_columns)


def prune_weights(obj, vertex_indices, normalize, digits=PRUNE_DIGITS):
    """指定した頂点で、小数点以下 digits 桁で表せる最小の値より小さいウェイトを 0 にする

    正規化する場合、ロックされていないウェイトがすべて 0 になって配分先が無くなる頂点は変更しない。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 対象の頂点のインデックス
        normalize (bool): True なら 0 にした後で正規化する
        digits (int, optional): 残す最小のウェイトを表す小数点以下の桁数。3 なら 0.001 未満を 0 にする. Defaults to PRUNE_DIGITS.
    """
    threshold = 10 ** -digits

    def prune(row, locked_columns):
        """1 頂点分のウェイトを Prune する

        Args:
            row (list[float]): 1 頂点分のウェイト
            locked_columns (set[int]): ロックされているインフルエンスの列。Prune しない

        Returns:
            list[float]: Prune したウェイト
        """
        pruned = [0.0 if w < threshold and c not in locked_columns else w for c, w in enumerate(row)]

        return _normalize_reduced_row(row, pruned, locked_columns) if normalize else pruned

    _modify_vertex_weights(obj, vertex_indices, prune)


def limit_influences(obj, vertex_indices, normalize, max_count=LIMIT_COUNT):
    """指定した頂点で、ウェイトを持つインフルエンスが max_count を超えていれば、小さいウェイトから 0 にして max_count 以内に収める

    超えていない頂点は変更しない。
    ロックされているインフルエンスは数に含めるが、0 にしない。
    正規化する場合、ロックされていないウェイトがすべて 0 になって配分先が無くなる頂点は変更しない。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 対象の頂点のインデックス
        normalize (bool): True なら 0 にした後で正規化する
        max_count (int, optional): 残すインフルエンス数. Defaults to LIMIT_COUNT.

    Returns:
        int: ロックされているインフルエンスのために max_count 以内に収められなかった頂点の数
    """
    exceeded_rows = []

    def limit(row, locked_columns):
        """1 頂点分のウェイトのインフルエンス数を制限する

        Args:
            row (list[float]): 1 頂点分のウェイト
            locked_columns (set[int]): ロックされているインフルエンスの列。0 にしない

        Returns:
            list[float]: 制限したウェイト
        """
        excess = sum(1 for w in row if w != 0.0) - max_count

        if excess <= 0:

            return row

        removable_columns = sorted((c for c, w in enumerate(row) if w != 0.0 and c not in locked_columns), key=lambda c: row[c])
        limited = list(row)

        for c in removable_columns[:excess]:
            limited[c] = 0.0

        if normalize:
            limited = _normalize_reduced_row(row, limited, locked_columns)

        if sum(1 for w in limited if w != 0.0) > max_count:
            exceeded_rows.append(limited)

        return limited

    _modify_vertex_weights(obj, vertex_indices, limit)

    return len(exceeded_rows)


def normalize_weights(obj, vertex_indices):
    """指定した頂点のウェイトを正規化する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 対象の頂点のインデックス
    """
    _modify_vertex_weights(obj, vertex_indices, _normalize_row)


def move_weights(obj, vertex_indices, pairs):
    """指定した頂点で、インフルエンスのウェイトを別のインフルエンスへ移す

    移し元のウェイトは 0 になるが、インフルエンスは skinCluster に残す。
    複数の組は、移す前のウェイトをもとに同時に移す。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        vertex_indices (list[int]): 対象の頂点のインデックス。None なら全頂点
        pairs (list[tuple[str, str]]): (移し元, 移し先) のインフルエンスのフルパス。どちらも skinCluster のインフルエンスであること
    """
    dp_obj, fn_skin = _get_skin_function_set(obj)
    influence_dps = fn_skin.influenceObjects()
    column_by_path = {dp.fullPathName(): i for i, dp in enumerate(influence_dps)}
    column_pairs = [(column_by_path[source], column_by_path[target]) for source, target in pairs if source != target]

    if vertex_indices is None:
        vertex_indices = range(om.MFnMesh(dp_obj).numVertices)

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(sorted(set(vertex_indices)))

    weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
    weights = list(weights)

    for start in range(0, len(weights), influence_count):
        row = weights[start:start + influence_count]
        new_row = list(row)

        for source_column, target_column in column_pairs:
            new_row[source_column] -= row[source_column]
            new_row[target_column] += row[source_column]

        weights[start:start + influence_count] = new_row

    influence_indices = om.MIntArray(range(len(influence_dps)))

    _set_weights(dp_obj, fn_skin, vtx_comp, influence_indices, weights)


def _export_weight(skincluster, filename, dir):
    """skinCluster のウェイトを頂点の接続情報付きで XML にエクスポートする

    ウェイトは小数点以下 5 桁で書き出し、0.001 未満の微小なウェイトも省かない。

    Args:
        skincluster (str): エクスポートする skinCluster
        filename (str): ウェイトファイル名
        dir (str): ウェイトファイルのディレクトリ
    """
    if nu.is_format_option_supported():
        cmds.deformerWeights(filename, export=True, vertexConnections=True, weightPrecision=5, weightTolerance=0.0000001, deformer=skincluster, format="XML", path=dir)
    else:
        cmds.deformerWeights(filename, export=True, vertexConnections=True, weightPrecision=5, weightTolerance=0.0000001, deformer=skincluster, path=dir)


def _duplicate_to_world(obj):
    """オブジェクトをルート直下に複製してトランスフォームをフリーズする

    頂点のローカル座標がワールド座標と一致する、頂点順の同じメッシュが得られる。

    Args:
        obj (str): 複製するオブジェクト

    Returns:
        str: 複製したオブジェクト
    """
    duplicated = cmds.duplicate(obj)[0]

    # ペアレント変更で名前が変わっても失敗時に削除できるよう UUID で追跡する
    duplicated_uuid = cmds.ls(duplicated, uuid=True)[0]

    try:
        # 子のトランスフォームと skinCluster が使っていた Orig などの中間シェイプは不要
        children = cmds.listRelatives(duplicated, children=True, type="transform", fullPath=True) or []
        intermediates = cmds.ls(cmds.listRelatives(duplicated, shapes=True, fullPath=True) or [], intermediateObjects=True, long=True)

        if children + intermediates:
            cmds.delete(children + intermediates)

        if cmds.listRelatives(duplicated, parent=True):
            duplicated = cmds.parent(duplicated, world=True)[0]

        # 複製元でロックされていたアトリビュートは複製でもロックされたままでフリーズできない
        for attr in ("translate", "rotate", "scale"):
            cmds.setAttr(duplicated + "." + attr, lock=False)

            for axis in "XYZ":
                cmds.setAttr(duplicated + "." + attr + axis, lock=False)

        cmds.makeIdentity(duplicated, apply=True, translate=True, rotate=True, scale=True)

    except Exception:
        remaining = cmds.ls(duplicated_uuid, long=True)

        if remaining:
            cmds.delete(remaining)

        raise

    return duplicated


def _backup_weights(obj):
    """全頂点のウェイトを、元に戻すために取得する

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム

    Returns:
        tuple[list[str], om.MDoubleArray]: (インフルエンスのフルパス, 頂点ごとにインフルエンスの順で並べたウェイト)
    """
    dp_obj, fn_skin = _get_skin_function_set(obj)
    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.setCompleteData(om.MFnMesh(dp_obj).numVertices)
    weights, _ = fn_skin.getWeights(dp_obj, vtx_comp)
    influences = [dp.fullPathName() for dp in fn_skin.influenceObjects()]

    return influences, weights


def _backup_rows(backup, column_by_path, influence_count, vertex_indices):
    """_backup_weights で取得したウェイトを、現在の skinCluster のインフルエンスの並びに並べ替える

    取得した後で追加されたインフルエンスのウェイトは 0 にする。

    Args:
        backup (tuple[list[str], om.MDoubleArray]): _backup_weights の返り値
        column_by_path (dict[str, int]): 現在のインフルエンスのフルパスと influenceObjects() での並び順の番号
        influence_count (int): 現在のインフルエンスの数
        vertex_indices (list[int]): 取り出す頂点のインデックス

    Returns:
        list[float]: vertex_indices の頂点ごとに現在のインフルエンスの順で並べたウェイト
    """
    backup_influences, backup_weights = backup
    backup_columns = [column_by_path[influence] for influence in backup_influences]
    backup_count = len(backup_influences)
    weights = []

    for v in vertex_indices:
        row = [0.0] * influence_count

        for i, column in enumerate(backup_columns):
            row[column] = backup_weights[v * backup_count + i]

        weights.extend(row)

    return weights


@contextlib.contextmanager
def _without_undo():
    """ブロック内の操作を Undo キューに記録しない. それまでの Undo キューは残す."""
    undo_enabled = cmds.undoInfo(q=True, stateWithoutFlush=True)
    cmds.undoInfo(stateWithoutFlush=False)

    try:
        yield

    finally:
        cmds.undoInfo(stateWithoutFlush=undo_enabled)


def _restore_weights(obj, backup, vertex_indices=None):
    """_backup_weights で取得したウェイトを正規化せずに書き戻す

    取得した後で追加されたインフルエンスのウェイトは 0 にする。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        backup (tuple[list[str], om.MDoubleArray]): _backup_weights の返り値
        vertex_indices (list[int], optional): 書き戻す頂点のインデックス。省略時は全頂点. Defaults to None.
    """
    dp_obj, fn_skin = _get_skin_function_set(obj)

    if vertex_indices is None:
        vertex_indices = range(om.MFnMesh(dp_obj).numVertices)

    # コンポーネント内の頂点の並びと、書き戻すウェイトの並びを確実に揃えるため昇順にする
    vertex_indices = sorted(vertex_indices)

    if not vertex_indices:

        return

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_indices)

    influence_dps = fn_skin.influenceObjects()
    column_by_path = {dp.fullPathName(): i for i, dp in enumerate(influence_dps)}
    weights = _backup_rows(backup, column_by_path, len(influence_dps), vertex_indices)

    influence_indices = om.MIntArray(range(len(influence_dps)))

    # 元のウェイトがそのまま入るよう、書き戻す間だけ skinCluster の正規化を止める
    normalize_attr = fn_skin.name() + ".normalizeWeights"
    normalize_mode = cmds.getAttr(normalize_attr)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, 0)

    fn_skin.setWeights(dp_obj, vtx_comp, influence_indices, om.MDoubleArray(weights), normalize=False)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, normalize_mode)


def _snapshot_weights(obj, skincluster):
    """現在のウェイトを snapshotState で保存し、Undo / Redo でここを通るときに復元されるようにする

    Undo できない編集の前後でそれぞれ呼ぶ。
    skinCluster の正規化が Interactive のまま復元すると Maya が正規化し直して警告を出すので、復元の間も None になるよう保存の前後で切り替える。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム
        skincluster (str): obj の skinCluster
    """
    normalize_attr = skincluster + ".normalizeWeights"
    normalize_mode = cmds.getAttr(normalize_attr)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, 0)

    cmds.snapshotState(targets=[obj], normal=False, position=False, color=False, smooth=False, weight=True)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, normalize_mode)


def _vertex_component_strings(obj, vertex_indices):
    """頂点インデックスを、連続する範囲をまとめたコンポーネント文字列にする

    Args:
        obj (str): メッシュのトランスフォーム
        vertex_indices (list[int]): 頂点のインデックス

    Returns:
        list[str]: "obj.vtx[0:9]" のような文字列のリスト
    """
    slist = om.MSelectionList()
    slist.add(obj)
    dp_obj = slist.getDagPath(0)

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_indices)

    component_list = om.MSelectionList()
    component_list.add((dp_obj, vtx_comp))

    return list(component_list.getSelectionStrings())


def _write_transferred_weights(obj, vertex_indices, transferred, apply_ratio, blend_ratios=None):
    """転送したウェイトを頂点ごとに正規化し、転送前のウェイトと混ぜて書き込む

    書き込むウェイト = 転送したウェイト * apply_ratio + 転送前のウェイト * (1.0 - apply_ratio)。
    blend_ratios を指定すると、頂点ごとに apply_ratio にその比率を掛けたものを適用する比率にする。
    転送したウェイトに無いインフルエンスは、転送したウェイトを 0 として混ぜる。転送したウェイトの合計が 0 の頂点は正規化しない。

    Args:
        obj (str): skinCluster を持つメッシュのトランスフォーム。転送したウェイトのインフルエンスをすべて持つこと
        vertex_indices (list[int]): 書き込む頂点のインデックス。昇順であること
        transferred (tuple[list[str], om.MDoubleArray]): (インフルエンスのフルパス, vertex_indices の順に頂点ごとにインフルエンスの順で並べた転送したウェイト)
        apply_ratio (float): 転送したウェイトを適用する比率
        blend_ratios (list[float], optional): vertex_indices の順に並べた、apply_ratio に掛ける比率 (0.0 - 1.0)。省略時はすべて 1.0. Defaults to None.
    """
    transferred_influences, transferred_weights = transferred
    transferred_weights = list(transferred_weights)
    transferred_count = len(transferred_influences)

    dp_obj, fn_skin = _get_skin_function_set(obj)
    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_indices)

    influence_dps = fn_skin.influenceObjects()
    influence_count = len(influence_dps)
    column_by_path = {dp.fullPathName(): i for i, dp in enumerate(influence_dps)}
    transferred_columns = [column_by_path[influence] for influence in transferred_influences]
    weights = [0.0] * (len(vertex_indices) * influence_count)
    ratios = [apply_ratio * ratio for ratio in blend_ratios] if blend_ratios is not None else [apply_ratio] * len(vertex_indices)

    for row_index in range(len(vertex_indices)):
        transferred_offset = row_index * transferred_count
        row = transferred_weights[transferred_offset:transferred_offset + transferred_count]
        total = sum(row)
        scale = ratios[row_index] / total if total > 0 else ratios[row_index]
        offset = row_index * influence_count

        for column, weight in zip(transferred_columns, row):
            weights[offset + column] = weight * scale

    if any(ratio < 1.0 for ratio in ratios):
        current_weights = fn_skin.getWeights(dp_obj, vtx_comp)[0]
        weights = [weight + (1.0 - ratios[i // influence_count]) * current for i, (weight, current) in enumerate(zip(weights, current_weights))]

    # 混ぜたウェイトがそのまま入るよう、書き込む間だけ skinCluster の正規化を止める
    normalize_attr = fn_skin.name() + ".normalizeWeights"
    normalize_mode = cmds.getAttr(normalize_attr)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, 0)

    fn_skin.setWeights(dp_obj, vtx_comp, om.MIntArray(range(influence_count)), om.MDoubleArray(weights), normalize=False)

    if normalize_mode != 0:
        cmds.setAttr(normalize_attr, normalize_mode)


def _transfer_weight_to_vertices(duplicated_source, influences, max_influence, target, target_skincluster, vertex_indices, apply_ratio, soft_weights=None):
    """バインド済みのターゲットの指定した頂点だけに、ルート直下に複製したソースからウェイトを転送する

    ターゲットをルート直下に複製してソースと同じインフルエンスでバインドし、指定した頂点だけに copySkinWeights (closestPoint) で転送してから、
    その頂点のウェイトをターゲットへ書き込む。全頂点には転送しないので、頂点の多いメッシュの一部の頂点への転送が速い。
    ソースのインフルエンスのうち足りないものはターゲットに追加し、ターゲットにだけあるインフルエンスのウェイトは 0 にする。
    転送したウェイト : 転送前のウェイト = apply_ratio : (1.0 - apply_ratio) で混ぜる。
    soft_weights を指定すると、その頂点も転送し、頂点ごとに apply_ratio にソフト選択の影響度を掛けた比率で混ぜる。

    Args:
        duplicated_source (str): ルート直下に複製してフリーズし、ソースのウェイトを写したソース
        influences (list[str]): ソースのインフルエンス
        max_influence (int): ソースの skinCluster の maximumInfluences
        target (str): ウェイトの転送先。skinCluster を持つこと
        target_skincluster (str): target の skinCluster
        vertex_indices (list[int]): 転送する頂点のインデックス
        apply_ratio (float): 転送したウェイトを適用する比率
        soft_weights (dict[int, float], optional): ソフト選択の頂点インデックスと影響度. Defaults to None.
    """
    vertex_indices, blend_ratios = _merge_soft_selection(vertex_indices, soft_weights or {})

    if not vertex_indices:

        return

    duplicated = _duplicate_to_world(target)

    try:
        cmds.skinCluster(*influences, duplicated, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)
        cmds.copySkinWeights(duplicated_source, *_vertex_component_strings(duplicated, vertex_indices), noMirror=True, surfaceAssociation="closestPoint", influenceAssociation=["name"])

        dp_duplicated, fn_duplicated_skin = _get_skin_function_set(duplicated)
        fn_comp = om.MFnSingleIndexedComponent()
        vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
        fn_comp.addElements(vertex_indices)
        transferred_weights, _ = fn_duplicated_skin.getWeights(dp_duplicated, vtx_comp)
        transferred_influences = [dp.fullPathName() for dp in fn_duplicated_skin.influenceObjects()]

    finally:
        cmds.delete(duplicated)

    backup = _backup_weights(target)
    missing = nu.list_diff(influences, cmds.skinCluster(target_skincluster, q=True, influence=True))

    try:
        if missing:
            cmds.skinCluster(target_skincluster, e=True, addInfluence=missing, weight=0)

        # API で書き込んだウェイトは Undo で元に戻らない
        _snapshot_weights(target, target_skincluster)
        _write_transferred_weights(target, vertex_indices, (transferred_influences, transferred_weights), apply_ratio, blend_ratios)
        _snapshot_weights(target, target_skincluster)

    except Exception:
        # ターゲットを転送前の状態に戻す
        added = [influence for influence in missing if influence in cmds.skinCluster(target_skincluster, q=True, influence=True)]

        if added:
            cmds.skinCluster(target_skincluster, e=True, removeInfluence=added)

        _restore_weights(target, backup)

        raise


def transfer_weight(source, targets, vertex_indices_by_target=None, apply_ratio=1.0, soft_weights_by_target=None):
    """ソースのウェイトをターゲットへワールド空間の位置で bilinear 転送する

    deformerWeights はオブジェクト空間の位置で対応付けるため、ソースとターゲットをそれぞれルート直下に複製してフリーズし、
    ソースのウェイトを写したソースの複製から、ターゲットの複製へ bilinear で転送する。
    その結果をターゲットへ書き込む。ウェイトを写す・書き込むのは API で行い、bilinear の転送だけ deformerWeights のファイルを使う。
    ターゲットがバインド済みなら現在の skinCluster を維持し、ソースのインフルエンスのうち足りないものを追加する。
    未バインドならソースと同じインフルエンスでバインドする。
    ターゲットにだけあるインフルエンスのウェイトは 0 にする。
    バインド済みのターゲットで転送する頂点を指定していれば、bilinear の代わりにソースの複製から copySkinWeights (closestPoint) でその頂点だけに転送する。
    未バインドのターゲットは、頂点の指定によらず全頂点に転送する。
    バインド済みのターゲットでは、転送する頂点のウェイトを 転送したウェイト : 転送前のウェイト = apply_ratio : (1.0 - apply_ratio) で混ぜる。
    バインド済みのターゲットで転送する頂点を指定していて soft_weights_by_target にソフト選択があれば、その頂点にも転送し、apply_ratio にソフト選択の影響度を掛けた比率で混ぜる。

    Args:
        source (str): ウェイトの転送元。skinCluster を持つこと
        targets (list[str]): ウェイトの転送先
        vertex_indices_by_target (dict[str, list[int]], optional): ターゲットごとの転送する頂点のインデックス。
            含まれないターゲットと値が None のターゲットは全頂点. Defaults to None.
        apply_ratio (float, optional): バインド済みのターゲットで転送したウェイトを適用する比率. Defaults to 1.0.
        soft_weights_by_target (dict[str, dict[int, float]], optional): ターゲットごとのソフト選択の頂点インデックスと影響度. Defaults to None.
    """
    source_skincluster = _get_skincluster(source)

    if not source_skincluster:
        cmds.warning("%s に skinCluster がありません" % source)

        return

    influences = cmds.skinCluster(source_skincluster, q=True, influence=True)
    max_influence = cmds.skinCluster(source_skincluster, q=True, maximumInfluences=True)

    temp_dir = tempfile.mkdtemp().replace("\\", "/") + "/"
    world_source_filename = "world_source.xml"
    duplicated_source = None

    try:
        # 部分転送で copySkinWeights の転送元に使うので、すべてのターゲットを処理するまで残す
        duplicated_source = _duplicate_to_world(source)
        duplicated_source_skincluster = cmds.skinCluster(*influences, duplicated_source, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

        _restore_weights(duplicated_source, _backup_weights(source))
        _export_weight(duplicated_source_skincluster, world_source_filename, temp_dir)

        for target in targets:
            if target == source:
                continue

            vertex_indices = (vertex_indices_by_target or {}).get(target)
            existing_skincluster = _get_skincluster(target)

            if vertex_indices is not None and existing_skincluster:
                _transfer_weight_to_vertices(duplicated_source, influences, max_influence, target, existing_skincluster, vertex_indices, apply_ratio, (soft_weights_by_target or {}).get(target))

                continue

            duplicated = _duplicate_to_world(target)

            try:
                duplicated_skincluster = cmds.skinCluster(*influences, duplicated, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

                # import は Python の予約語なのでショートネームで指定する
                cmds.deformerWeights(world_source_filename, im=True, method="bilinear", deformer=duplicated_skincluster, path=temp_dir)
                transferred = _backup_weights(duplicated)

            finally:
                cmds.delete(duplicated)

            target_skincluster = _get_skincluster(target)
            is_new_bind = not target_skincluster
            backup = None if is_new_bind else _backup_weights(target)
            original_shapes = cmds.listRelatives(target, shapes=True, fullPath=True) or []
            missing = []

            try:
                if target_skincluster:
                    target_influences = cmds.skinCluster(target_skincluster, q=True, influence=True)
                    missing = nu.list_diff(influences, target_influences)

                    if missing:
                        cmds.skinCluster(target_skincluster, e=True, addInfluence=missing, weight=0)

                else:
                    target_skincluster = cmds.skinCluster(*influences, target, toSelectedBones=True, maximumInfluences=max_influence, obeyMaxInfluences=False)[0]

                # API で書き込んだウェイトは Undo で元に戻らない
                _snapshot_weights(target, target_skincluster)

                vertex_count = cmds.polyEvaluate(target, vertex=True)
                _write_transferred_weights(target, list(range(vertex_count)), transferred, 1.0 if is_new_bind else apply_ratio)

                _snapshot_weights(target, target_skincluster)

            except Exception:
                # このターゲットを転送前の状態に戻す
                if is_new_bind:
                    created_skincluster = _get_skincluster(target)

                    if created_skincluster:
                        cmds.skinCluster(created_skincluster, e=True, unbind=True)

                    # アンバインドしてもバインド時に作られた Orig シェイプは残る
                    created_shapes = nu.list_diff(cmds.listRelatives(target, shapes=True, fullPath=True) or [], original_shapes)

                    if created_shapes:
                        cmds.delete(created_shapes)

                else:
                    added = [influence for influence in missing if influence in cmds.skinCluster(target_skincluster, q=True, influence=True)]

                    if added:
                        cmds.skinCluster(target_skincluster, e=True, removeInfluence=added)

                    _restore_weights(target, backup)

                raise

    finally:
        if duplicated_source and cmds.objExists(duplicated_source):
            cmds.delete(duplicated_source)

        shutil.rmtree(temp_dir, ignore_errors=True)


class WeightMonitor(object):
    """skinCluster のウェイトの変更を監視する."""

    def __init__(self, on_changed):
        """コンストラクタ.

        Args:
            on_changed (function): ウェイトが変更されるたびに引数なしで呼ぶ関数。1 回の操作で頂点の数だけ呼ばれることがある
        """
        self.on_changed = on_changed
        self.callback_ids = []
        self.node_handles = []
        self.weight_attributes = ()

    def start(self, skinclusters):
        """監視を始める. 別の skinCluster を監視していれば付け替える.

        Args:
            skinclusters (list[str]): 監視する skinCluster。1 つ以上
        """
        nodes = [om.MGlobal.getSelectionListByName(skincluster).getDependNode(0) for skincluster in skinclusters]

        if self.callback_ids and all(handle.isValid() for handle in self.node_handles) and [handle.object() for handle in self.node_handles] == nodes:

            return

        self.stop()

        fn_node = om.MFnDependencyNode(nodes[0])
        self.weight_attributes = (fn_node.attribute("weightList"), fn_node.attribute("weights"))
        self.node_handles = [om.MObjectHandle(node) for node in nodes]
        self.callback_ids = [om.MNodeMessage.addNodeDirtyPlugCallback(node, self.on_plug_dirty) for node in nodes]

    def stop(self):
        """監視をやめる."""
        for callback_id in self.callback_ids:
            om.MMessage.removeCallback(callback_id)

        self.callback_ids = []

    def on_plug_dirty(self, node, plug, client_data):
        """skinCluster のプラグが変更されたときのコールバック. ジョイントの移動などウェイト以外の変更は無視する.

        Args:
            node (om.MObject): skinCluster
            plug (om.MPlug): 変更されたプラグ
            client_data (object): 使わない
        """
        if plug.attribute() in self.weight_attributes:
            self.on_changed()


class WeightTableDelegate(QStyledItemDelegate):
    """スプレッドシートのセルを描画する.

    KEEP_BACKGROUND_ROLE が True のセルは、選択していても選択色で塗らずに背景色を見せる。
    選択していることは選択色の枠で示す。
    UNIFORM_ROLE があるセルは、True なら ◯、False なら ... を右上に描く。
    """

    def paint(self, painter, option, index):
        """セルを描画する.

        Args:
            painter (QPainter): 描画に使うペインター
            option (QStyleOptionViewItem): 描画のオプション
            index (QModelIndex): 描画するセルのインデックス
        """
        if index.data(KEEP_BACKGROUND_ROLE) and option.state & QStyle.State_Selected:
            unselected_option = QStyleOptionViewItem(option)
            unselected_option.state &= ~QStyle.State_Selected
            super().paint(painter, unselected_option, index)

            painter.save()
            painter.setPen(QPen(option.palette.highlight().color(), 2))
            painter.drawRect(option.rect.adjusted(1, 1, -1, -1))
            painter.restore()

        else:
            super().paint(painter, option, index)

        is_uniform = index.data(UNIFORM_ROLE)

        if is_uniform is not None:
            self.paint_uniform_mark(painter, option, is_uniform, index.data(Qt.ForegroundRole))

    def paint_uniform_mark(self, painter, option, is_uniform, foreground):
        """セルの右上に、全頂点のウェイトが一致していれば ◯、平均値なら ... を描く.

        Args:
            painter (QPainter): 描画に使うペインター
            option (QStyleOptionViewItem): 描画のオプション
            is_uniform (bool): 全頂点のウェイトが一致していれば True
            foreground (QBrush): セルに設定されている文字色。設定されていなければ None
        """
        # UI スケールに追従するよう、セルの高さを基準にする
        size = option.rect.height() * 0.3
        margin = option.rect.height() * 0.12
        mark_rect = QRectF(option.rect.right() - margin - size, option.rect.top() + margin, size, size)
        color = option.palette.highlightedText().color() if option.state & QStyle.State_Selected else option.palette.text().color()

        if foreground is not None:
            color = foreground.color()

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)

        if is_uniform:
            painter.setPen(QPen(color, size * 0.15))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(mark_rect)

        else:
            dot_size = size * 0.28
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)

            for i in range(3):
                painter.drawEllipse(QRectF(mark_rect.left() + (size - dot_size) / 2 * i, mark_rect.center().y() - dot_size / 2, dot_size, dot_size))

        painter.restore()


class ReplaceInfluenceDialog(QDialog):
    """インフルエンスの置換ダイアログ.

    左に置換前、右に置換後のインフルエンス名を 1 行に 1 つずつ書き、同じ行同士で置換前から置換後へウェイトを移す。
    インフルエンスは消去しない。
    """

    def __init__(self, targets, influences, move_callback, parent=None):
        """コンストラクタ.

        Args:
            targets (list[tuple[str, list[int]]]): (ウェイトを移すメッシュのトランスフォーム, 対象の頂点のインデックス) のリスト。頂点が None なら全頂点
            influences (list[str]): 置換前の欄に入れておくインフルエンス名
            move_callback (function): 入力を確かめた後にウェイトを移す関数。(targets, (移し元, 移し先) のフルパスのリスト) を受け取る
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super().__init__(parent)
        self.targets = targets
        self.move_callback = move_callback

        self.setWindowTitle("インフルエンスの置換")
        self.setModal(True)
        self.setAttribute(Qt.WA_DeleteOnClose)

        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        margin = round(10 * scale)

        column = QVBoxLayout(self)
        column.setContentsMargins(margin, margin, margin, margin)

        self.te_sources = QPlainTextEdit("\n".join(influences))
        self.te_targets = QPlainTextEdit()

        edit_row = QHBoxLayout()

        for text_edit in (self.te_sources, self.te_targets):
            text_edit.setLineWrapMode(QPlainTextEdit.NoWrap)
            text_edit.setMinimumSize(round(160 * scale), round(300 * scale))
            edit_row.addWidget(text_edit)

        column.addLayout(edit_row)

        # 同じ行同士が対応するので、縦スクロールを左右で揃える
        self.te_sources.verticalScrollBar().valueChanged.connect(self.te_targets.verticalScrollBar().setValue)
        self.te_targets.verticalScrollBar().valueChanged.connect(self.te_sources.verticalScrollBar().setValue)

        move_button = QPushButton("ウェイトの移動")
        move_button.clicked.connect(self.on_move)
        cancel_button = QPushButton("キャンセル")
        cancel_button.clicked.connect(self.reject)

        button_row = QHBoxLayout()
        button_row.addWidget(move_button)
        button_row.addWidget(cancel_button)
        column.addLayout(button_row)

    def on_move(self, *args):
        """入力を確かめてウェイトを移し、ダイアログを閉じる.

        入力に問題があれば行番号を付けて伝え、ダイアログは閉じない。
        置換前のインフルエンスは、対象のオブジェクトのどれかにバインドされていればよい。
        置換前を持つオブジェクトに置換後のインフルエンスがバインドされていなければ、インフルエンスとして追加するかを尋ねる。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        for obj, _ in self.targets:
            if not cmds.objExists(obj) or not is_skinned_mesh(obj):
                self.show_message("%s に skinCluster がありません" % obj, ["OK"])

                return

        all_bound_paths = [_get_bound_paths(obj) for obj, _ in self.targets]
        sources = self.te_sources.toPlainText().splitlines()
        targets = self.te_targets.toPlainText().splitlines()
        errors = []
        pairs = []
        unbound_targets = []

        for line_number in range(1, max(len(sources), len(targets)) + 1):
            source = sources[line_number - 1].strip() if line_number <= len(sources) else ""
            target = targets[line_number - 1].strip() if line_number <= len(targets) else ""

            if not source and not target:
                continue

            if not source:
                errors.append("%d: 置換前のインフルエンス名がありません" % line_number)
                continue

            if not target:
                errors.append("%d: 置換後のインフルエンス名がありません" % line_number)
                continue

            source_paths = cmds.ls(source, long=True)

            if len(source_paths) != 1:
                errors.append("%d:%s は存在しません" % (line_number, source))
                continue

            source_bound_paths = [bound_paths for bound_paths in all_bound_paths if source_paths[0] in bound_paths]

            if not source_bound_paths:
                errors.append("%d:%s はバインドされていません" % (line_number, source))
                continue

            target_paths = cmds.ls(target, type="joint", long=True)

            if len(target_paths) != 1:
                errors.append("%d:%s は存在しません" % (line_number, target))
                continue

            if any(target_paths[0] not in bound_paths for bound_paths in source_bound_paths) and target_paths[0] not in unbound_targets:
                unbound_targets.append(target_paths[0])

            pairs.append((source_paths[0], target_paths[0]))

        if errors:
            self.show_message("\n".join(errors), ["OK"])

            return

        if not pairs:
            self.show_message("置換するインフルエンスがありません", ["OK"])

            return

        if unbound_targets:
            names = "\n".join(nu.get_basename(path) for path in unbound_targets)
            condition = "バインドされていないオブジェクトがあります" if len(self.targets) > 1 else "バインドされていません"
            result = self.show_message("以下のジョイントは%s。インフルエンスとして追加しますか?\n\n%s" % (condition, names), ["追加", "キャンセル"])

            if result != "追加":

                return

        self.move_callback(self.targets, pairs)
        self.accept()

    def show_message(self, message, buttons):
        """このダイアログを親にしたメッセージボックスを表示し、押したボタンの文字列を返す.

        Maya の confirmDialog はメインウィンドウを親にするので、モーダルのこのダイアログより前に出るよう、このダイアログを親にする。

        Args:
            message (str): 表示するメッセージ
            buttons (list[str]): ボタンの文字列。先頭が既定のボタン、末尾がウィンドウを閉じたときのボタン

        Returns:
            str: 押したボタンの文字列
        """
        box = QMessageBox(self)
        box.setWindowTitle(self.windowTitle())
        box.setText(message)
        push_buttons = [box.addButton(label, QMessageBox.ActionRole) for label in buttons]
        box.setDefaultButton(push_buttons[0])
        box.setEscapeButton(push_buttons[-1])

        # PySide2 には exec が無く exec_ だけがある
        (box.exec if hasattr(box, "exec") else box.exec_)()
        clicked = box.clickedButton()

        return clicked.text() if clicked else buttons[-1]


class CurvePreview(QWidget):
    """ソフト選択のカーブを表示するウィジェット. 横軸が位置 (左端が選択の中心)、縦軸が値."""

    def __init__(self, curve, parent=None):
        """コンストラクタ.

        Args:
            curve (str): softSelect -softSelectCurve の文字列
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super().__init__(parent)
        self.curve = curve

    def set_curve(self, curve):
        """表示するカーブを変えて再描画する.

        Args:
            curve (str): softSelect -softSelectCurve の文字列
        """
        self.curve = curve
        self.update()

    def sample_points(self):
        """カーブを折れ線で描くための点を求める.

        キーの補間が 0 (なし) なら次のキーまで値を保ち、1 (線形) なら直線、それ以外 (スムーズ・スプライン) は smoothstep で近似する。

        Returns:
            list[tuple[float, float]]: 位置の昇順に並べた (位置, 値) のリスト。キーが無ければ空
        """
        numbers = [float(n) for n in self.curve.split(",") if n.strip()]
        keys = sorted((numbers[i + 1], numbers[i], int(numbers[i + 2])) for i in range(0, len(numbers) - 2, 3))

        if not keys:

            return []

        points = [(0.0, keys[0][1])]

        for (p0, v0, interpolation), (p1, v1, _) in zip(keys, keys[1:]):
            for i in range(CURVE_SEGMENTS + 1):
                t = i / CURVE_SEGMENTS

                if interpolation == 0:
                    ratio = 0.0 if t < 1.0 else 1.0
                elif interpolation == 1:
                    ratio = t
                else:
                    ratio = t * t * (3.0 - 2.0 * t)

                points.append((p0 + (p1 - p0) * t, v0 + (v1 - v0) * ratio))

        points.append((1.0, keys[-1][1]))

        return points

    def paintEvent(self, event):
        """背景・枠とカーブを描く.

        Args:
            event (QPaintEvent): 描画イベント
        """
        margin = 6
        rect = QRectF(self.rect()).adjusted(margin, margin, -margin, -margin)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#2b2b2b"))
        painter.setPen(QPen(QColor("#555555"), 1))
        painter.drawRect(rect)

        path = QPainterPath()

        for i, (position, value) in enumerate(self.sample_points()):
            point = QPointF(rect.left() + rect.width() * position, rect.bottom() - rect.height() * value)

            if i == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)

        painter.setPen(QPen(QColor("#e0e0e0"), 2))
        painter.drawPath(path)
        painter.end()


class SoftSelectCurveDialog(QDialog):
    """ソフト選択のカーブ設定ダイアログ.

    上にカーブのプレビュー、下にプリセットのボタンとスライダーを置く。
    プリセットのボタンやスライダーでカーブを変えると、その場でソフト選択に適用する。
    スライダーの値は閉じたときに呼び出し元に返す。
    """

    def __init__(self, slider_values, on_closed, parent=None):
        """コンストラクタ.

        Args:
            slider_values (dict[str, float]): スライダーの初期値。DEFAULT_CURVE_SLIDER_VALUES と同じキー
            on_closed (function): ダイアログを閉じたときに、スライダーの値を DEFAULT_CURVE_SLIDER_VALUES と同じキーの辞書で受け取る関数
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super().__init__(parent)
        self.on_closed = on_closed

        self.setWindowTitle("ソフト選択のカーブ設定")
        self.setAttribute(Qt.WA_DeleteOnClose)

        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        margin = round(10 * scale)

        column = QVBoxLayout(self)
        column.setContentsMargins(margin, margin, margin, margin)

        self.curve_preview = CurvePreview(cmds.softSelect(q=True, softSelectCurve=True))
        self.curve_preview.setFixedSize(round(220 * scale), round(220 * scale))
        column.addWidget(self.curve_preview, 0, Qt.AlignHCenter)

        self.sliders = {}

        for key in DEFAULT_CURVE_SLIDER_VALUES:
            slider = QSlider(Qt.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(round(slider_values[key] * 100))
            self.sliders[key] = slider

        # 0 側のイーズ範囲はカーブの右端から左へ広がるので、つまみの位置がカーブ上の範囲の境界と同じ向きに動くようにする
        self.sliders["ease_zero"].setInvertedAppearance(True)

        # スライダーは対応するプリセットのボタンを押すまで使えない
        self.enable_sliders([])

        self.sliders["round_size"].valueChanged.connect(self.on_round)
        self.sliders["ease_one"].valueChanged.connect(self.on_ease)
        self.sliders["ease_zero"].valueChanged.connect(self.on_ease)

        preset_grid = QGridLayout()
        preset_grid.setColumnStretch(2, 1)

        for row, (label, handler) in enumerate((("リニア", self.on_linear), ("サインカーブ", self.on_sine), ("角丸", self.on_round), ("イーズ", self.on_ease))):
            button = QPushButton(label)
            button.clicked.connect(handler)
            preset_grid.addWidget(button, row, 0)

        preset_grid.addWidget(QLabel("サイズ"), 2, 1)
        preset_grid.addWidget(self.sliders["round_size"], 2, 2)
        preset_grid.addWidget(QLabel("1側"), 3, 1)
        preset_grid.addWidget(self.sliders["ease_one"], 3, 2)
        preset_grid.addWidget(QLabel("0側"), 4, 1)
        preset_grid.addWidget(self.sliders["ease_zero"], 4, 2)
        column.addLayout(preset_grid)

        falloff_group = QButtonGroup(self)
        falloff_row = QHBoxLayout()
        current_falloff = cmds.softSelect(q=True, softSelectFalloff=True)

        for label, falloff in (("Volume", SOFT_SELECT_VOLUME), ("Surface", SOFT_SELECT_SURFACE), ("Global", SOFT_SELECT_GLOBAL), ("Object", SOFT_SELECT_OBJECT)):
            radio_button = QRadioButton(label)
            radio_button.setChecked(falloff == current_falloff)
            radio_button.clicked.connect(lambda *args, falloff=falloff: self.set_falloff(falloff))
            falloff_group.addButton(radio_button)
            falloff_row.addWidget(radio_button)

        falloff_row.addStretch()
        column.addLayout(falloff_row)

    def get_slider_values(self):
        """スライダーの値を取得する.

        Returns:
            dict[str, float]: DEFAULT_CURVE_SLIDER_VALUES と同じキーで、0.0 - 1.0 の値
        """
        return {key: slider.value() / 100.0 for key, slider in self.sliders.items()}

    def set_curve(self, curve):
        """カーブをプレビューに表示し、ソフト選択に適用する.

        Args:
            curve (str): softSelect -softSelectCurve の文字列
        """
        self.curve_preview.set_curve(curve)
        cmds.softSelect(e=True, softSelectCurve=curve)

    def set_falloff(self, falloff):
        """ソフト選択の減衰モードを切り替える.

        Args:
            falloff (int): softSelect -softSelectFalloff の値。SOFT_SELECT_VOLUME / SOFT_SELECT_SURFACE / SOFT_SELECT_GLOBAL / SOFT_SELECT_OBJECT
        """
        cmds.softSelect(e=True, softSelectFalloff=falloff)

    def enable_sliders(self, keys):
        """指定したスライダーだけを使えるようにし、他は無効にする.

        Args:
            keys (list[str]): 使えるようにするスライダーのキー。DEFAULT_CURVE_SLIDER_VALUES のキー
        """
        for key, slider in self.sliders.items():
            slider.setEnabled(key in keys)

    def on_linear(self, *args):
        """リニアのプリセットをカーブに設定する. スライダーはすべて無効にする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.enable_sliders([])
        self.set_curve(linear_curve())

    def on_sine(self, *args):
        """サインカーブのプリセットをカーブに設定する. スライダーはすべて無効にする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.enable_sliders([])
        self.set_curve(sine_curve())

    def on_round(self, *args):
        """角丸のプリセットを、サイズのスライダーの値でカーブに設定する. サイズのスライダーだけを使えるようにする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.enable_sliders(["round_size"])
        self.set_curve(round_curve(self.get_slider_values()["round_size"]))

    def on_ease(self, *args):
        """イーズのプリセットを、1 側・0 側のスライダーの値でカーブに設定する. 1 側・0 側のスライダーだけを使えるようにする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.enable_sliders(["ease_one", "ease_zero"])
        values = self.get_slider_values()
        self.set_curve(ease_curve(values["ease_one"], values["ease_zero"]))

    def done(self, result):
        """ダイアログを閉じるときに、スライダーの値を呼び出し元に返す.

        Args:
            result (int): ダイアログの結果
        """
        self.on_closed(self.get_slider_values())
        super().done(result)


class LevelsBar(QWidget):
    """レベル補正のスライダー.

    黒から白へのグラデーションのバーの下に、三角形のつまみを並べる。つまみの値は 0.0 - 1.0。
    つまみの位置の制約は持たず、ドラッグした値を呼び出し元に渡し、呼び出し元が set_values で位置を決める。
    """

    def __init__(self, handle_colors, on_drag, parent=None):
        """コンストラクタ.

        Args:
            handle_colors (list[str]): 左から順に並ぶつまみの塗りの色
            on_drag (function): つまみをドラッグしたときに、つまみの番号とマウスの位置の値 (0.0 - 1.0) を受け取る関数
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super().__init__(parent)
        self.handle_colors = handle_colors
        self.on_drag = on_drag
        self.values = [0.0] * len(handle_colors)

        # ドラッグしているつまみの番号。ドラッグしていなければ None
        self.drag_index = None

        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        self.bar_height = round(12 * scale)
        self.handle_size = round(10 * scale)
        self.setFixedHeight(self.bar_height + self.handle_size + 1)
        self.setMinimumWidth(round(220 * scale))

    def set_values(self, values):
        """つまみの値を設定して描き直す.

        Args:
            values (list[float]): つまみの値 (0.0 - 1.0)。handle_colors と同じ数
        """
        self.values = list(values)
        self.update()

    def value_to_x(self, value):
        """値をウィジェットの x 座標にする. 端のつまみがはみ出さないよう、左右につまみの半分の余白を取る.

        Args:
            value (float): 値 (0.0 - 1.0)

        Returns:
            float: x 座標
        """
        margin = self.handle_size / 2.0

        return margin + value * (self.width() - margin * 2)

    def x_to_value(self, x):
        """ウィジェットの x 座標を値にする.

        Args:
            x (float): x 座標

        Returns:
            float: 0.0 - 1.0 に収めた値
        """
        margin = self.handle_size / 2.0
        width = self.width() - margin * 2

        if width <= 0:

            return 0.0

        return min(max((x - margin) / width, 0.0), 1.0)

    def mousePressEvent(self, event):
        """左ボタンを押した位置に最も近いつまみのドラッグを始め、その位置へ動かす.

        Args:
            event (QMouseEvent): マウスイベント
        """
        if event.button() != Qt.LeftButton:

            return

        x = event.pos().x()
        self.drag_index = min(range(len(self.values)), key=lambda i: abs(self.value_to_x(self.values[i]) - x))
        self.on_drag(self.drag_index, self.x_to_value(x))

    def mouseMoveEvent(self, event):
        """ドラッグしているつまみをマウスの位置へ動かす.

        Args:
            event (QMouseEvent): マウスイベント
        """
        if self.drag_index is not None:
            self.on_drag(self.drag_index, self.x_to_value(event.pos().x()))

    def mouseReleaseEvent(self, event):
        """ドラッグを終える.

        Args:
            event (QMouseEvent): マウスイベント
        """
        self.drag_index = None

    def paintEvent(self, event):
        """グラデーションのバーとつまみを描く.

        Args:
            event (QPaintEvent): ペイントイベント
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        left = self.value_to_x(0.0)
        right = self.value_to_x(1.0)
        gradient = QLinearGradient(left, 0, right, 0)
        gradient.setColorAt(0.0, QColor(0, 0, 0))
        gradient.setColorAt(1.0, QColor(255, 255, 255))
        painter.fillRect(QRectF(left, 0, right - left, self.bar_height), gradient)

        half = self.handle_size / 2.0
        top = self.bar_height
        painter.setPen(QPen(QColor(160, 160, 160)))

        for value, color in zip(self.values, self.handle_colors):
            x = self.value_to_x(value)
            painter.setBrush(QColor(color))
            painter.drawPolygon(QPolygonF([QPointF(x, top), QPointF(x - half, top + self.handle_size), QPointF(x + half, top + self.handle_size)]))


class LevelsDialog(QDialog):
    """ウェイトのレベル補正ダイアログ.

    開いたとき (と [再取得] を押したとき) の選択頂点のウェイトを保持し、スライダーを動かすたびに保持したウェイトにレベル補正をかけてメッシュに書き込む。
    スライダーを動かしている間の書き込みは Undo に記録せず、[確定] で保持したウェイトに戻してから Undo できる形で書き込む。
    [確定] せずにウィンドウを閉じたときは保持したウェイトに戻す。
    正規化対象・ロック・編集後にRound はツールウィンドウの設定に従う。
    """

    def __init__(self, tool, on_closed, parent=None):
        """コンストラクタ.

        Args:
            tool (NN_ToolWindow): 正規化対象などの設定を読み、ウェイトを書き込むツールウィンドウ
            on_closed (function): ダイアログを閉じたときに引数なしで呼ぶ関数
            parent (QWidget, optional): 親ウィジェット. Defaults to None.
        """
        super().__init__(parent)
        self.tool = tool
        self.on_closed = on_closed

        # (対象のオブジェクト, 頂点のインデックス, 取得したときのウェイト (_backup_weights の返り値)) のリスト
        self.targets = []

        # レベル補正をかけたウェイトを書き込んでいて、取得したときのウェイトと異なれば True
        self.is_previewing = False

        # 書き込みを予約していれば True
        self.is_preview_pending = False

        # [確定] で閉じるときは True
        self.is_confirmed = False

        # レベル補正をかけるインフルエンスのフルパス。リストの選択を変えても、切り替えを決めるまではこちらを使う
        self.target_influences = []

        # リストの選択の変更による切り替えを予約していれば True
        self.is_switch_pending = False

        # 入力の中間のつまみの、黒と白の間での位置 (0.0 - 1.0)。黒や白を動かしてもこの比率を保つ
        self.mid_ratio = 0.5

        self.setWindowTitle("レベル補正")
        self.setAttribute(Qt.WA_DeleteOnClose)

        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        margin = round(10 * scale)

        column = QVBoxLayout(self)
        column.setContentsMargins(margin, margin, margin, margin)

        main_row = QHBoxLayout()
        column.addLayout(main_row, 1)

        levels_column = QVBoxLayout()
        main_row.addLayout(levels_column, 1)

        self.input_bar = LevelsBar(["#000000", "#808080", "#ffffff"], self.on_input_drag)
        self.output_bar = LevelsBar(["#000000", "#ffffff"], self.on_output_drag)
        self.input_labels = [QLabel() for _ in range(3)]
        self.output_labels = [QLabel() for _ in range(2)]

        for title, bar, labels in (("入力レベル", self.input_bar, self.input_labels), ("出力レベル", self.output_bar, self.output_labels)):
            levels_column.addWidget(QLabel(title))
            levels_column.addWidget(bar)

            label_row = QHBoxLayout()

            for i, label in enumerate(labels):
                if i > 0:
                    label_row.addStretch()

                label_row.addWidget(label)

            levels_column.addLayout(label_row)

        levels_column.addStretch()

        self.influence_list = QListWidget()
        self.influence_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.influence_list.setMinimumWidth(round(160 * scale))
        self.influence_list.itemSelectionChanged.connect(self.schedule_switch)
        main_row.addWidget(self.influence_list)

        button_row = QHBoxLayout()

        for label, handler in (("再取得", self.on_reacquire), ("確定", self.on_confirm), ("リセット", self.on_reset)):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(handler)
            button_row.addWidget(button)

        column.addLayout(button_row)

        self.reset_sliders()

    def reset_sliders(self):
        """スライダーを初期値 (ウェイトが変わらない値) に戻す."""
        self.mid_ratio = 0.5
        self.input_bar.set_values([0.0, 0.5, 1.0])
        self.output_bar.set_values([0.0, 1.0])
        self.update_labels()

    def get_levels(self):
        """スライダーの位置からレベル補正の値を求める.

        中間のつまみの位置 p (黒と白の間の比率) に入力したウェイトが 0.5 になるよう、ガンマは p ^ (1 / ガンマ) = 0.5 から求める。

        Returns:
            tuple[float, float, float, float, float]: DEFAULT_LEVELS と同じ並びの (入力の黒, ガンマ, 入力の白, 出力の黒, 出力の白)
        """
        in_black, _, in_white = self.input_bar.values
        out_black, out_white = self.output_bar.values

        # 中央ちょうどなら誤差なく 1.0 にして、初期値と比べられるようにする
        gamma = 1.0 if self.mid_ratio == 0.5 else math.log(self.mid_ratio) / math.log(0.5)

        return (in_black, gamma, in_white, out_black, out_white)

    def update_labels(self):
        """スライダーの下にレベル補正の値を表示する."""
        in_black, gamma, in_white, out_black, out_white = self.get_levels()

        for label, text in zip(self.input_labels + self.output_labels, ("%.3f" % in_black, "%.2f" % gamma, "%.3f" % in_white, "%.3f" % out_black, "%.3f" % out_white)):
            label.setText(text)

    def on_input_drag(self, index, value):
        """入力レベルのつまみを動かす.

        黒と白は LEVELS_MIN_RANGE より近づけない。黒や白を動かしたら、中間は黒と白の間での比率を保って動く。
        中間は LEVELS_MIN_GAMMA - LEVELS_MAX_GAMMA のガンマになる範囲だけ動く。

        Args:
            index (int): つまみの番号。0 が黒、1 が中間、2 が白
            value (float): マウスの位置の値 (0.0 - 1.0)
        """
        in_black, _, in_white = self.input_bar.values

        if index == 0:
            in_black = min(value, in_white - LEVELS_MIN_RANGE)
        elif index == 2:
            in_white = max(value, in_black + LEVELS_MIN_RANGE)
        else:
            ratio = (value - in_black) / (in_white - in_black)
            self.mid_ratio = min(max(ratio, 0.5 ** LEVELS_MAX_GAMMA), 0.5 ** LEVELS_MIN_GAMMA)

        self.input_bar.set_values([in_black, in_black + (in_white - in_black) * self.mid_ratio, in_white])
        self.update_labels()
        self.schedule_preview()

    def on_output_drag(self, index, value):
        """出力レベルのつまみを動かす. 黒と白は入れ替わってもよい (ウェイトが反転する).

        Args:
            index (int): つまみの番号。0 が黒、1 が白
            value (float): マウスの位置の値 (0.0 - 1.0)
        """
        values = list(self.output_bar.values)
        values[index] = value
        self.output_bar.set_values(values)
        self.update_labels()
        self.schedule_preview()

    def get_target_influences(self):
        """リストで選択しているインフルエンスを取得する.

        Returns:
            list[str]: インフルエンスのフルパス
        """
        return [item.data(Qt.UserRole) for item in self.influence_list.selectedItems()]

    def acquire(self, selected_influences):
        """選択頂点とそのウェイトを取得し直して保持する. スライダーは初期値に戻す.

        オブジェクトだけを選択していれば全頂点を対象にする。複数のオブジェクトを選択していれば、すべてを対象にする。
        リストには、どれかのオブジェクトの対象の頂点に 0 より大きいウェイトを持つインフルエンスを並べ、selected_influences にあるものを選択する。

        Args:
            selected_influences (list[str]): リストで選択するインフルエンスのフルパス

        Returns:
            bool: 取得できれば True。skinCluster を持つメッシュを選択していなければ警告を出して False を返し、保持している内容は変えない
        """
        targets = get_selected_targets()

        if not targets:
            cmds.warning("skinCluster を持つメッシュが選択されていません")

            return False

        edit_targets = get_edit_targets(targets)

        if not edit_targets:
            cmds.warning("頂点が選択されていません")

            return False

        self.targets = [(obj, vertex_indices, _backup_weights(obj)) for obj, vertex_indices in edit_targets]
        self.is_previewing = False
        self.is_preview_pending = False
        self.is_switch_pending = False
        self.reset_sliders()

        weighted = set()

        for _, vertex_indices, (backup_influences, backup_weights) in self.targets:
            count = len(backup_influences)
            weighted.update(path for i, path in enumerate(backup_influences) if path not in weighted and any(backup_weights[v * count + i] > 0.0 for v in vertex_indices))

        names = sorted(((cmds.ls(path)[0], path) for path in weighted), key=lambda x: x[0].lower())

        # 選択の変更で切り替えを予約しないようにする
        self.influence_list.blockSignals(True)
        self.influence_list.clear()

        for name, path in names:
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, path)
            self.influence_list.addItem(item)

        self.influence_list.blockSignals(False)
        self.select_list_influences(selected_influences)
        self.target_influences = self.get_target_influences()

        return True

    def select_list_influences(self, influences):
        """リストの選択を指定したインフルエンスに置き換える. 選択の変更で切り替えは予約しない.

        Args:
            influences (list[str]): 選択するインフルエンスのフルパス
        """
        self.influence_list.blockSignals(True)

        for i in range(self.influence_list.count()):
            item = self.influence_list.item(i)
            item.setSelected(item.data(Qt.UserRole) in influences)

        self.influence_list.blockSignals(False)

    def schedule_switch(self, *args):
        """リストの選択を変えたら、マウスのボタンを離してからインフルエンスを切り替えるよう予約する.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        if self.is_switch_pending:

            return

        self.is_switch_pending = True
        QTimer.singleShot(0, self.switch_influences)

    def switch_influences(self):
        """レベル補正をかけるインフルエンスをリストの選択に切り替える.

        書き込んだレベル補正があれば、確定・リセット・キャンセルを尋ねる。
        確定ならレベル補正を Undo できる形で書き込み、その結果を保持し直してから切り替える。
        リセットならレベル補正を破棄して保持したウェイトに戻してから切り替える。どちらもスライダーは初期値に戻す。
        キャンセルならリストの選択を元に戻し、切り替えない。スライダーもそのまま。
        """
        # 予約した後で閉じたか再取得した
        if not self.is_switch_pending:

            return

        # ドラッグで範囲選択している途中にダイアログを出さないよう、離すまで待つ
        if QApplication.mouseButtons() != Qt.NoButton:
            QTimer.singleShot(50, self.switch_influences)

            return

        self.is_switch_pending = False
        influences = self.get_target_influences()

        if set(influences) == set(self.target_influences):

            return

        if self.is_previewing and self.get_existing_targets():
            names = ", ".join(cmds.ls(self.target_influences) or self.target_influences)
            answer = cmds.confirmDialog(title="レベル補正", message="%s の編集を確定しますか?" % names, button=["確定", "リセット", "キャンセル"], defaultButton="確定", cancelButton="キャンセル", dismissString="キャンセル")

            if answer == "キャンセル":
                self.select_list_influences(self.target_influences)

                return

            self.is_preview_pending = False

            if answer == "確定":
                self.tool.commit_levels(self.get_existing_targets(), self.target_influences, self.get_levels())
                self.targets = [(obj, vertex_indices, _backup_weights(obj)) for obj, vertex_indices, _ in self.get_existing_targets()]
            else:
                self.tool.restore_levels(self.get_existing_targets(), self.target_influences)

            self.is_previewing = False
            self.reset_sliders()

        self.target_influences = influences
        self.schedule_preview()

    def get_existing_targets(self):
        """対象のうち、シーンに残っているオブジェクトのものを取得する.

        Returns:
            list[tuple[str, list[int], tuple[list[str], om.MDoubleArray]]]: self.targets と同じ形式のリスト
        """
        return [target for target in self.targets if cmds.objExists(target[0])]

    def schedule_preview(self, *args):
        """レベル補正をかけたウェイトの書き込みを予約する. ドラッグ中に何度呼ばれても 1 回にまとめる.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        if self.is_preview_pending:

            return

        self.is_preview_pending = True
        QTimer.singleShot(0, self.apply_preview)

    def apply_preview(self):
        """保持したウェイトにレベル補正をかけて書き込む. Undo には記録しない.

        スライダーが初期値か、インフルエンスを選択していなければ、保持したウェイトに戻す。
        """
        # 予約した後で確定・キャンセル・再取得した
        if not self.is_preview_pending:

            return

        self.is_preview_pending = False

        targets = self.get_existing_targets()

        if not targets:

            return

        levels = self.get_levels()
        influences = self.target_influences

        if levels == DEFAULT_LEVELS or not influences:
            if self.is_previewing:
                self.tool.restore_levels(targets, influences)

            self.is_previewing = False
        else:
            with _without_undo():
                self.tool.apply_levels(targets, influences, levels, False)

            self.is_previewing = True

    def on_reacquire(self, *args):
        """現在の選択頂点とウェイトを取得し直す. スライダーは初期値に戻し、リストの選択は同じインフルエンスがあれば残す.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.acquire(self.target_influences)

    def on_reset(self, *args):
        """スライダーを初期値に戻す. ウェイトも保持したウェイトに戻る.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.reset_sliders()
        self.schedule_preview()

    def on_confirm(self, *args):
        """レベル補正を Undo できる形で書き込んで閉じる.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.is_preview_pending = False

        if self.is_previewing:
            self.tool.commit_levels(self.get_existing_targets(), self.target_influences, self.get_levels())

        self.is_previewing = False
        self.is_confirmed = True
        self.accept()

    def done(self, result):
        """閉じるときに、確定していなければ保持したウェイトに戻す.

        Args:
            result (int): ダイアログの結果
        """
        self.is_preview_pending = False
        self.is_switch_pending = False

        if not self.is_confirmed and self.is_previewing:
            self.tool.restore_levels(self.get_existing_targets(), self.target_influences)

        self.is_previewing = False
        self.on_closed()
        super().done(result)


class NN_ToolWindow(MayaQWidgetBaseMixin, QMainWindow):
    """ここにツールの説明."""

    visible_row_count = 6
    edit_values = (0.0, 0.01, 0.05, 0.1, 0.5, 1.0)
    default_display_digits = 7
    max_display_digits = 15
    default_round_digits = ROUND_DIGITS
    max_round_digits = 15
    default_prune_digits = PRUNE_DIGITS
    min_prune_digits = 1
    max_prune_digits = 15
    default_limit_count = LIMIT_COUNT
    min_limit_count = 1
    max_limit_count = 99
    header_row_color = "#4e7193"
    locked_row_color = "#666666"
    unbound_row_color = "#7a4660"
    partially_bound_color = "#e8a0c0"
    partially_bound_text_color = "#202020"
    missing_joint_color = "#7a2020"
    zero_weight_text_color = "#3c8fb0"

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

        # 閉じても隠れるだけだと、ウィンドウを親にした scriptJob が残って選択のたびに表を作り直し続ける
        self.setAttribute(Qt.WA_DeleteOnClose)

        self.settings = QSettings("NNTools", window_name)

        cmds.selectPref(trackSelectionOrder=True)

        self.copied_objects = []

        # スプレッドシートに表示しているオブジェクトと平均を取った頂点のリスト。None の頂点は全頂点
        self.table_targets = []

        # 表示をロックしている間も表示の対象にするオブジェクト。このうち一部だけを選択すると table_targets はその一部だけになる
        self.table_objects = []

        # シーンで選択しているジョイント。バインドやウェイトによらず表に並べる
        self.selected_joints = []

        # 表で選択しているセルの (インフルエンス名, 列)。表を作り直したり空にしたりしても選択を保つため、表とは別に持つ
        self.selected_cells = set()

        # 表に並べているインフルエンスのうち、表示しているオブジェクトのどれにもバインドされていないもの
        self.unbound_influences = set()

        # 表示しているオブジェクトの一部にだけバインドされているインフルエンス名と、それを持たないオブジェクト
        self.missing_objects_by_influence = {}

        # 表示しているオブジェクトのどれかにバインドされている全インフルエンスの平均ウェイト。表示しているオブジェクトが無ければ空
        self.average_weight_by_name = {}

        # 正規化しないで編集するために Normalize Weights を None にした skinCluster
        self.unnormalized_skinclusters = set()

        # ソフト選択のカーブ設定ダイアログのスライダーの値
        self.curve_slider_values = dict(DEFAULT_CURVE_SLIDER_VALUES)

        # 開いているソフト選択のカーブ設定ダイアログ。開いていなければ None
        self.curve_dialog = None

        # 開いているレベル補正ダイアログ。開いていなければ None
        self.levels_dialog = None

        # 設定を UI に反映している間は変更による保存をしない
        self.is_applying_settings = False

        # 列幅をプログラムから変えている間は、列幅の変更による 2 列目の調整をしない
        self.is_adjusting_columns = False

        # ウェイトが変更されてから表を更新するまで True
        self.is_weight_update_pending = False

        # ウィンドウが破棄されるときには self のメソッドを呼べないので、監視の解除は self を介さずに行う
        weight_monitor = WeightMonitor(self.on_weights_changed)
        self.weight_monitor = weight_monitor
        self.destroyed.connect(lambda *args: weight_monitor.stop())

    def create(self):
        """ウィンドウの作成と表示."""
        # resize で resizeEvent が保存値を上書きする前に読んでおく
        geometry = self.settings.value("geometry")

        self.layout()
        self.load_settings()
        self.connect_save_settings()

        # 初期サイズは幅が推奨サイズ、高さが最小サイズ
        self.resize(self.sizeHint().width(), self.minimumSizeHint().height())

        if geometry:
            self.restoreGeometry(geometry)

        self.show()

        self.restore_column_widths()

        # ウィンドウを親にしてウィンドウと一緒に破棄されるようにする
        cmds.scriptJob(event=["SelectionChanged", self.update_table], parent=window_name)
        self.update_table()

    def update_table(self, *args, selection=None, edited_weights=None):
        """選択に合わせてスプレッドシートにインフルエンスとウェイトの平均値を表示する.

        複数のオブジェクトを選択していれば、すべての対象頂点の平均にする。
        並び順とゼロの非表示は UI のラジオボタンとチェックボックスに従う。
        インフルエンスの親・子にチェックがあれば、ウェイトが 0 でないインフルエンスの親・子をウェイトが 0 でも追加する。
        追加したインフルエンスは「追加インフルエンスにも適用」にチェックがある場合だけゼロの非表示の対象になる。
        インフルエンスのみ取得にチェックがあれば、オブジェクト選択時はウェイトを読まず、インフルエンスだけをウェイトを * にして表示する。
        何も選択していないか、skinCluster を持たないメッシュなどの変形可能なジオメトリを選択していれば表をクリアする。
        ただし選択しているインフルエンスはウェイトを空欄にして表に残す。
        skinCluster を持つメッシュと一緒にジョイントを選択していれば、選択の順番によらず、そのジョイントも表に加える。
        skinCluster を持つメッシュを選択せずにジョイントを選択していれば表をクリアし、シーンで選択しているジョイントと表で選択しているインフルエンスをウェイトを空欄にして表示する。
        メッシュを選択する前に、編集するインフルエンスを表で選択できるようにするため。
        ジョイント以外の skinCluster を持ち得ないものを選択していれば、表示しているオブジェクトのまま作り直す。
        表示をロックしている場合は選択によらず表示しているオブジェクトのまま作り直す。
        ただし表示しているオブジェクトを選択していれば、選択しているオブジェクトと頂点だけの平均にする。
        作り直しで行が並び替わったり、表を空にした後でも、ツール内で保持している選択をインフルエンス名で選択し直す。
        選択しているインフルエンスは、ウェイトが 0 でもフィルタにマッチしなくても表から省かない。
        肯定フィルタを入力していれば、名前がマッチするものだけを表示する。
        否定フィルタを入力していれば、名前がマッチするものを表示しない。
        追加パターンにマッチする名前のバインド済みジョイントは、フィルタやゼロの非表示によらず表示する。
        選択で表示するオブジェクトが決まったとき、正規化しないを選んでいても、その skinCluster の正規化が None 以外なら正規化対象を全部に戻す。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
            selection (list[tuple[str, list[int]]], optional): 取得済みの get_selected_targets の返り値。省略時は選択を取得する. Defaults to None.
            edited_weights (dict[str, tuple[str, list[str], list[int], list[float]]], optional): get_average_weights に渡す、直前に書き込んだウェイト. Defaults to None.
        """
        selected_influences = set(influence for influence, _ in self.selected_cells)
        targets = selection if selection is not None else get_selected_targets()
        self.selected_joints = cmds.ls(selection=True, type="joint")

        if self.cb_lock_table.isChecked() and self.table_targets:
            self.selected_joints = []
            self.table_targets = [(obj, vertex_indices) for obj, vertex_indices in targets if obj in self.table_objects] or self.table_targets

        elif targets:
            self.table_targets = targets
            self.table_objects = [obj for obj, _ in targets]

            for obj in self.table_objects:
                self.reset_normalize_mode_for(obj)

        elif self.selected_joints:
            self.table_targets = []

        else:
            first_object = get_first_selected_object()

            if first_object is None or cmds.listRelatives(first_object, shapes=True, type="controlPoint"):
                self.table_targets = []

        self.remove_deleted_targets()

        if not self.table_targets:
            self.average_weight_by_name = {}

            # 表示するオブジェクトが無くても、選択しているインフルエンスと選択しているジョイントはウェイトを空欄にして表示する
            influences = selected_influences | set(self.selected_joints)

            if self.rb_sort_by_full_path.isChecked():
                influences = sorted(influences, key=lambda x: (cmds.ls(x, long=True) or [x])[0].lower())
            else:
                influences = sorted(influences, key=lambda x: x.lower())

            self.set_table_rows("", [(influence, "") for influence in influences])
            self.restore_table_selection()
            self.update_relative_tables()
            self.update_normalize_joint_color()
            self.update_weight_monitor()

            return

        self.update_table_rows(edited_weights)
        self.update_weight_monitor()

    def remove_deleted_targets(self):
        """表示しているオブジェクトから、シーンに無くなったものを除く."""
        self.table_targets = [(obj, vertex_indices) for obj, vertex_indices in self.table_targets if cmds.objExists(obj)]

    def get_skinned_table_targets(self):
        """表示しているオブジェクトのうち、現在も skinCluster を持つメッシュを取得する.

        Returns:
            list[tuple[str, list[int]]]: (オブジェクトのロングネーム, 頂点インデックスのリスト) のリスト。頂点が None なら全頂点
        """
        return [(obj, vertex_indices) for obj, vertex_indices in self.table_targets if cmds.objExists(obj) and is_skinned_mesh(obj)]

    def get_table_header(self):
        """見出しに表示する、表示しているオブジェクトの名前と説明を取得する.

        Returns:
            tuple[str, str]: (見出しの文字列, ツールチップ)。オブジェクトが 1 つなら見出しは名前だけで、ツールチップは空
        """
        names = [nu.get_basename(obj) for obj, _ in self.table_targets]

        if len(names) == 1:

            return names[0], ""

        lines = [obj if vertex_indices is None else "%s（%d 頂点）" % (obj, len(vertex_indices)) for obj, vertex_indices in self.table_targets]

        return "[%d] %s" % (len(names), ", ".join(names)), "\n".join(lines)

    def update_table_rows(self, edited_weights=None):
        """表示しているオブジェクトの現在のウェイトでスプレッドシートの行を作り直す. シーンは変更しない.

        Args:
            edited_weights (dict[str, tuple[str, list[str], list[int], list[float]]], optional): get_average_weights に渡す、直前に書き込んだウェイト. Defaults to None.
        """
        self.is_weight_update_pending = False
        selected_influences = set(influence for influence, _ in self.selected_cells)
        influences_by_object = {obj: [dp.partialPathName() for dp in _get_skin_function_set(obj)[1].influenceObjects()] for obj, _ in self.get_skinned_table_targets()}

        # ハイポリで全頂点のウェイトを読むと止まるため、オブジェクト選択時はインフルエンスだけを取得してウェイトは不明 (None) にする
        influences_only = self.cb_influences_only.isChecked() and all(vertex_indices is None for _, vertex_indices in self.table_targets)

        if influences_only:
            weight_by_name = {influence: None for influences in influences_by_object.values() for influence in influences}
            uniform_by_name = {}
        else:
            average_weights = get_average_weights(self.table_targets, edited_weights)
            weight_by_name = {influence: weight for influence, weight, _ in average_weights}
            uniform_by_name = {influence: is_uniform for influence, _, is_uniform in average_weights}

        self.average_weight_by_name = dict(weight_by_name)
        bound_influences = set(weight_by_name)
        missing_objects_by_influence = {}

        for influence in bound_influences:
            missing_objects = [obj for obj, influences in influences_by_object.items() if influence not in influences]

            if missing_objects:
                missing_objects_by_influence[influence] = missing_objects

        # ウェイトが不明なインフルエンスは 0 でないとは分からないので、親・子を加えない
        weighted_influences = [influence for influence, weight in weight_by_name.items() if weight is not None and weight != 0.0]

        added_influences = set()

        # インフルエンス名 (partialPathName) と揃えるため、フルパスで取得して cmds.ls で一意な最短名にする
        if self.cb_influence_parent.isChecked():
            for influence in weighted_influences:
                parents = cmds.listRelatives(influence, parent=True, fullPath=True)

                if parents:
                    added_influences.update(cmds.ls(parents))

        if self.cb_influence_child.isChecked():
            for influence in weighted_influences:
                children = cmds.listRelatives(influence, children=True, type="transform", fullPath=True)

                if children:
                    added_influences.update(cmds.ls(children))

        # 表示していないインフルエンスを編集する状況を避けるため、選択しているインフルエンスは必ず表に残す
        kept_influences = set(selected_influences) | set(self.selected_joints)

        # 追加パターンにマッチするバインド済みジョイントは、フィルタやゼロの非表示によらず常に表示する
        case_sensitive = self.cb_case_sensitive.isChecked()
        add_regex = _compile_pattern(self.le_add_pattern.text(), case_sensitive)

        if add_regex:
            bound_joints = cmds.ls(list(weight_by_name), type="joint")
            kept_influences.update(influence for influence in bound_joints if add_regex.search(nu.get_basename(influence)))

        # skinCluster のインフルエンスでなければウェイトは 0
        for influence in added_influences | kept_influences:
            weight_by_name.setdefault(influence, 0.0)

        include_regex = _compile_pattern(self.le_include_pattern.text(), case_sensitive)
        exclude_regex = _compile_pattern(self.le_exclude_pattern.text(), case_sensitive)
        hide_zero = self.cb_hide_zero.isChecked()
        apply_to_added = self.cb_apply_to_added_influences.isChecked()
        weights = []

        for influence, weight in weight_by_name.items():
            if influence not in kept_influences:
                if include_regex and not include_regex.search(nu.get_basename(influence)):
                    continue

                if exclude_regex and exclude_regex.search(nu.get_basename(influence)):
                    continue

                if hide_zero and weight == 0.0 and (apply_to_added or influence not in added_influences):
                    continue

            weights.append((influence, weight))

        # ウェイトが不明ならウェイト順は名前順にする
        if self.rb_sort_by_weight.isChecked() and not influences_only:
            weights.sort(key=lambda x: x[1], reverse=True)
        elif self.rb_sort_by_full_path.isChecked():
            weights.sort(key=lambda x: (cmds.ls(x[0], long=True) or [x[0]])[0].lower())
        else:
            weights.sort(key=lambda x: x[0].lower())

        # どのオブジェクトにもバインドされていないインフルエンスのウェイトは 0 ではなく空欄にする
        # ウェイトが不明な場合は、ジョイント選択時などの空欄と区別できるよう数値と同じ文字数の * にする
        digits = self.get_display_digits()
        unknown_weight_text = "*" * len("%.*f" % (digits, 0.0))
        rows = []

        for influence, weight in weights:
            if influence not in bound_influences:
                rows.append((influence, ""))
            elif weight is None:
                rows.append((influence, unknown_weight_text))
            else:
                rows.append((influence, "%.*f" % (digits, weight)))

        header, header_tooltip = self.get_table_header()
        self.set_table_rows(header, rows, set(influence for influence, _ in weights) - bound_influences, uniform_by_name, missing_objects_by_influence, header_tooltip)
        self.restore_table_selection()
        self.update_relative_tables()
        self.update_normalize_joint_color()

    def update_weight_monitor(self):
        """リアルタイム更新が有効なら表示しているオブジェクトの skinCluster を監視し、そうでなければ監視をやめる."""
        skinclusters = []

        if self.cb_realtime_update.isChecked() and self.isVisible():
            skinclusters = [_get_skincluster(obj) for obj, _ in self.get_skinned_table_targets()]

        if skinclusters:
            self.weight_monitor.start(skinclusters)
        else:
            self.weight_monitor.stop()

    def on_weights_changed(self):
        """監視している skinCluster のウェイトが変更されたら、操作が終わってから 1 回だけ表を更新する."""
        if self.is_weight_update_pending:

            return

        self.is_weight_update_pending = True
        QTimer.singleShot(0, self.update_table_after_weight_change)

    def update_table_after_weight_change(self):
        """ウェイトの変更を表に反映する. マウスのボタンを押している間とセルの入力中は待つ."""
        # 待っている間に別の操作で表が更新されたか、監視をやめた
        if not self.is_weight_update_pending or not self.weight_monitor.callback_ids:
            self.is_weight_update_pending = False

            return

        # ペイントのストローク中に更新を繰り返したり、入力中のセルを消したりしないようにする
        if QApplication.mouseButtons() != Qt.NoButton or self.table.state() == QAbstractItemView.EditingState:
            QTimer.singleShot(50, self.update_table_after_weight_change)

            return

        self.remove_deleted_targets()

        if not self.table_targets:
            self.is_weight_update_pending = False

            return

        self.update_table_rows()

    def restore_table_selection(self):
        """ツール内で保持している選択を、スプレッドシートのセルにインフルエンス名で選択し直す."""
        # 選択し直しで on_table_selection_changed が呼ばれないようにする
        self.table.blockSignals(True)

        for row_index in range(1, self.table.rowCount()):
            influence = self.table.item(row_index, 0).text()

            if not influence:
                continue

            for column_index in range(self.table.columnCount()):
                if (influence, column_index) in self.selected_cells:
                    self.table.item(row_index, column_index).setSelected(True)

        self.table.blockSignals(False)

    def layout(self):
        """UI レイアウト."""
        scale = cmds.mayaDpiSetting(query=True, realScaleValue=True)
        outer_margin = round(10 * scale)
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

        self.le_apply_ratio = QLineEdit("1.0")
        validator = QDoubleValidator(0.0, 1.0, 3, self)
        validator.setNotation(QDoubleValidator.StandardNotation)
        self.le_apply_ratio.setValidator(validator)
        self.le_apply_ratio.setFixedWidth(self.le_apply_ratio.fontMetrics().horizontalAdvance("0.000") + round(12 * scale))
        self.slider_apply_ratio = QSlider(Qt.Horizontal)
        self.slider_apply_ratio.setRange(0, 100)
        self.slider_apply_ratio.setValue(100)
        self.le_apply_ratio.textEdited.connect(self.on_apply_ratio_edited)
        self.slider_apply_ratio.valueChanged.connect(self.on_apply_ratio_slider_changed)

        apply_ratio_row = QHBoxLayout()
        apply_ratio_row.setSpacing(spacing)
        apply_ratio_row.addWidget(QLabel("適用率"))
        apply_ratio_row.addWidget(self.le_apply_ratio)
        apply_ratio_row.addWidget(self.slider_apply_ratio, 1)
        column.addLayout(apply_ratio_row)

        column.addWidget(self.create_separator())

        self.rb_sort_by_weight = QRadioButton("ウェイト順")
        self.rb_sort_by_name = QRadioButton("名前順")
        self.rb_sort_by_full_path = QRadioButton("フルパス順")
        self.rb_sort_by_weight.setChecked(True)

        sort_group = QButtonGroup(self)
        sort_group.addButton(self.rb_sort_by_weight)
        sort_group.addButton(self.rb_sort_by_name)
        sort_group.addButton(self.rb_sort_by_full_path)

        self.cb_hide_zero = QCheckBox("ゼロを非表示")
        self.cb_apply_to_added_influences = QCheckBox("追加インフルエンスにも適用")

        # toggled は切り替えで 2 つのボタンから発行されるので、クリックした方だけが発行する clicked を使う
        self.rb_sort_by_name.clicked.connect(self.update_table)
        self.rb_sort_by_weight.clicked.connect(self.update_table)
        self.rb_sort_by_full_path.clicked.connect(self.update_table)
        self.cb_hide_zero.toggled.connect(self.update_table)

        self.cb_lock_table = QCheckBox("表示をロック")
        self.cb_lock_table.toggled.connect(self.update_table)

        self.le_display_digits = QLineEdit(str(self.default_display_digits))
        self.le_display_digits.setValidator(QIntValidator(0, self.max_display_digits, self))
        self.le_display_digits.setFixedWidth(self.le_display_digits.fontMetrics().horizontalAdvance("000") + round(12 * scale))
        self.le_display_digits.textChanged.connect(self.update_table)

        # 列の位置を揃えるため 3 行を 1 つのグリッドに並べる
        display_grid = QGridLayout()
        display_grid.setSpacing(spacing)
        display_grid.setColumnStretch(0, 1)
        display_grid.setColumnStretch(1, 1)
        display_grid.setColumnStretch(2, 1)
        display_grid.addWidget(self.rb_sort_by_weight, 0, 0)
        display_grid.addWidget(self.rb_sort_by_name, 0, 1)
        display_grid.addWidget(self.rb_sort_by_full_path, 0, 2)
        display_grid.addWidget(self.cb_hide_zero, 1, 0)
        display_grid.addWidget(self.cb_apply_to_added_influences, 1, 1, 1, 2)
        display_grid.addWidget(self.cb_lock_table, 2, 0)

        self.cb_case_sensitive = QCheckBox("正規表現で大文字・小文字を区別")
        self.cb_case_sensitive.toggled.connect(self.update_table)
        display_grid.addWidget(self.cb_case_sensitive, 2, 1, 1, 2)
        column.addLayout(display_grid)

        self.le_include_pattern = QLineEdit()
        self.le_exclude_pattern = QLineEdit()
        self.le_add_pattern = QLineEdit()

        pattern_grid = QGridLayout()
        pattern_grid.setSpacing(spacing)
        pattern_grid.addWidget(QLabel("肯定フィルタ"), 0, 0)
        pattern_grid.addWidget(self.le_include_pattern, 0, 1)
        pattern_grid.addWidget(QLabel("否定フィルタ"), 1, 0)
        pattern_grid.addWidget(self.le_exclude_pattern, 1, 1)
        pattern_grid.addWidget(QLabel("追加パターン"), 2, 0)
        pattern_grid.addWidget(self.le_add_pattern, 2, 1)

        self.parent_table = self.create_relative_table()
        self.child_table = self.create_relative_table()
        pattern_grid.addWidget(QLabel("親"), 3, 0)
        pattern_grid.addWidget(self.parent_table, 3, 1)
        pattern_grid.addWidget(QLabel("子"), 4, 0)
        pattern_grid.addWidget(self.child_table, 4, 1)
        column.addLayout(pattern_grid)

        self.le_include_pattern.textChanged.connect(self.update_table)
        self.le_exclude_pattern.textChanged.connect(self.update_table)
        self.le_add_pattern.textChanged.connect(self.update_table)

        self.table = QTableWidget(0, 2)

        # 折り返すと、見出しに並べたオブジェクト名が途中で切れても省略記号が付かない
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)

        # 2 列目の右端をドラッグすると合計の幅が変わるので、幅は 1 列目に合わせて変えるだけにする
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.table.viewport().installEventFilter(self)
        self.table.horizontalHeader().sectionResized.connect(self.on_column_resized)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.on_table_context_menu)
        self.table.itemChanged.connect(self.on_table_item_changed)
        self.table.cellDoubleClicked.connect(self.on_table_cell_double_clicked)
        self.table.setItemDelegate(WeightTableDelegate(self.table))
        self.table.itemSelectionChanged.connect(self.on_table_selection_changed)

        # 最小の高さを visible_row_count 行分にし、ウィンドウを縦に広げた分だけ伸ばす
        frame = self.table.frameWidth() * 2
        header_height = self.table.horizontalHeader().sizeHint().height()
        self.table.setMinimumHeight(self.table.verticalHeader().defaultSectionSize() * self.visible_row_count + header_height + frame)
        column.addWidget(self.table)

        self.set_table_rows("", [])

        column.addWidget(self.create_separator())
        column.addWidget(QLabel("追加表示インフルエンス"))

        self.cb_influence_parent = QCheckBox("インフルエンスの親")
        self.cb_influence_child = QCheckBox("インフルエンスの子")
        self.cb_deform_influence = QCheckBox("変形インフルエンス")
        self.cb_deform_influence_parent = QCheckBox("変形インフルエンスの親")

        checkbox_grid = QGridLayout()
        checkbox_grid.setSpacing(spacing)
        checkbox_grid.addWidget(self.cb_influence_parent, 0, 0)
        checkbox_grid.addWidget(self.cb_influence_child, 0, 1)
        checkbox_grid.addWidget(self.cb_deform_influence, 1, 0)
        checkbox_grid.addWidget(self.cb_deform_influence_parent, 1, 1)

        self.cb_apply_to_added_influences.toggled.connect(self.update_table)
        self.cb_influence_parent.toggled.connect(self.update_table)
        self.cb_influence_child.toggled.connect(self.update_table)
        column.addLayout(checkbox_grid)

        column.addWidget(self.create_separator())
        column.addWidget(QLabel("編集モード"))

        self.rb_edit_set = QRadioButton("Set")
        self.rb_edit_add = QRadioButton("Add")
        self.rb_edit_add_percent = QRadioButton("Add%")
        self.rb_edit_set.setChecked(True)

        edit_mode_group = QButtonGroup(self)
        edit_mode_row = QHBoxLayout()
        edit_mode_row.setSpacing(spacing)

        for radio_button in (self.rb_edit_set, self.rb_edit_add, self.rb_edit_add_percent):
            edit_mode_group.addButton(radio_button)
            edit_mode_row.addWidget(radio_button)

        curve_button = QPushButton("カーブ設定")
        curve_button.clicked.connect(self.on_soft_select_curve)
        edit_mode_row.addWidget(curve_button)
        column.addLayout(edit_mode_row)

        value_row = QHBoxLayout()
        value_row.setSpacing(spacing)

        for value in self.edit_values:
            button = QPushButton("%.2f" % value)
            button.clicked.connect(lambda *args, value=value: self.on_edit_value(value))
            value_row.addWidget(button)

        column.addLayout(value_row)

        self.le_prune_digits = QLineEdit(str(self.default_prune_digits))
        self.le_prune_digits.setValidator(QIntValidator(self.min_prune_digits, self.max_prune_digits, self))
        self.le_prune_digits.setToolTip("Prune の桁数（小数点以下、%d - %d）\n3 なら 0.001 未満、6 なら 0.000001 未満のウェイトを 0 にします" % (self.min_prune_digits, self.max_prune_digits))

        self.le_round_digits = QLineEdit(str(self.default_round_digits))
        self.le_round_digits.setValidator(QIntValidator(0, self.max_round_digits, self))
        self.le_round_digits.setToolTip("Round の桁数（小数点以下、0 - %d）\n3 ならウェイトを 0.001 単位に四捨五入します\n「編集後にRound」でも使います" % self.max_round_digits)

        self.le_limit_count = QLineEdit(str(self.default_limit_count))
        self.le_limit_count.setValidator(QIntValidator(self.min_limit_count, self.max_limit_count, self))
        self.le_limit_count.setToolTip("Limit で残すインフルエンス数（%d - %d）\n超えている頂点で、小さいウェイトから 0 にします" % (self.min_limit_count, self.max_limit_count))

        round_row = QHBoxLayout()
        round_row.setSpacing(spacing)

        for label, handler, value_edit in (("Prune", self.on_prune, self.le_prune_digits), ("Round", self.on_round, self.le_round_digits), ("Limit", self.on_limit, self.le_limit_count)):
            if round_row.count():
                round_row.addSpacing(round(12 * scale))

            button = QPushButton(label)
            button.clicked.connect(handler)

            if label == "Limit":
                button.setToolTip("Shift クリックで、インフルエンス数が超えている頂点を選択します")

            round_row.addWidget(button, 1)
            value_edit.setFixedWidth(value_edit.fontMetrics().horizontalAdvance("000") + round(12 * scale))
            round_row.addWidget(value_edit)

        column.addLayout(round_row)

        normalize_button = QPushButton("Normalize")
        normalize_button.clicked.connect(self.on_normalize)
        normalize_button.setToolTip("Shift クリックで、ウェイトの合計が 1.0 でない頂点を選択します")
        column.addWidget(normalize_button)

        self.cb_round_after_edit = QCheckBox("編集後にRound")
        self.cb_keep_tiny_weights = QCheckBox("微細ウェイトを残す")

        after_edit_row = QHBoxLayout()
        after_edit_row.setSpacing(spacing)
        after_edit_row.addWidget(self.cb_round_after_edit)
        after_edit_row.addWidget(self.cb_keep_tiny_weights)
        after_edit_row.addStretch()
        column.addLayout(after_edit_row)

        column.addWidget(self.create_separator())
        column.addWidget(QLabel("正規化対象"))

        self.rb_normalize_all = QRadioButton("全部")
        self.rb_normalize_parent = QRadioButton("親のみ")
        self.rb_normalize_child = QRadioButton("子のみ")
        self.rb_normalize_specified = QRadioButton("指定")
        self.rb_normalize_none = QRadioButton("なし")
        self.le_normalize_joint = QLineEdit()
        self.le_normalize_joint.textChanged.connect(self.update_normalize_joint_color)
        self.le_normalize_joint.setContextMenuPolicy(Qt.CustomContextMenu)
        self.le_normalize_joint.customContextMenuRequested.connect(self.on_normalize_joint_context_menu)
        self.rb_normalize_all.setChecked(True)

        normalize_group = QButtonGroup(self)
        normalize_row = QHBoxLayout()
        normalize_row.setSpacing(spacing)

        for radio_button in (self.rb_normalize_all, self.rb_normalize_parent, self.rb_normalize_child, self.rb_normalize_none):
            normalize_group.addButton(radio_button)
            normalize_row.addWidget(radio_button)

        column.addLayout(normalize_row)

        normalize_group.addButton(self.rb_normalize_specified)
        normalize_specified_row = QHBoxLayout()
        normalize_specified_row.setSpacing(spacing)
        normalize_specified_row.addWidget(self.rb_normalize_specified)
        normalize_specified_row.addWidget(self.le_normalize_joint, 1)
        column.addLayout(normalize_specified_row)

        self.rb_normalize_all.clicked.connect(self.on_normalize_mode_changed)
        self.rb_normalize_parent.clicked.connect(self.on_normalize_mode_changed)
        self.rb_normalize_child.clicked.connect(self.on_normalize_mode_changed)
        self.rb_normalize_specified.clicked.connect(self.on_normalize_mode_changed)
        self.rb_normalize_none.clicked.connect(self.on_normalize_mode_changed)

        column.addWidget(self.create_separator())

        levels_button = QPushButton("レベル補正")
        levels_button.clicked.connect(lambda *args: self.open_levels_dialog([]))
        column.addWidget(levels_button)

        column.addWidget(self.create_separator())

        self.cb_influences_only = QCheckBox("インフルエンスのみ取得")
        self.cb_influences_only.toggled.connect(self.update_table)

        self.cb_realtime_update = QCheckBox("リアルタイム更新")
        self.cb_realtime_update.setChecked(True)
        self.cb_realtime_update.toggled.connect(self.update_table)

        option_row = QHBoxLayout()
        option_row.addWidget(self.cb_influences_only)
        option_row.addWidget(self.cb_realtime_update)
        option_row.addStretch()
        option_row.addWidget(QLabel("表示桁"))
        option_row.addWidget(self.le_display_digits)
        column.addLayout(option_row)

        for radio_button in self.findChildren(QRadioButton):
            radio_button.setFixedHeight(round(radio_button.sizeHint().height() * 1.25))

    def get_saved_checkboxes(self):
        """設定を保存するチェックボックスを取得する.

        Returns:
            dict[str, QCheckBox]: 設定ファイルのキーとチェックボックス。初期値はリアルタイム更新だけチェックあり
        """
        return {
            "hide_zero": self.cb_hide_zero,
            "apply_to_added_influences": self.cb_apply_to_added_influences,
            "case_sensitive": self.cb_case_sensitive,
            "influence_parent": self.cb_influence_parent,
            "influence_child": self.cb_influence_child,
            "deform_influence": self.cb_deform_influence,
            "deform_influence_parent": self.cb_deform_influence_parent,
            "round_after_edit": self.cb_round_after_edit,
            "keep_tiny_weights": self.cb_keep_tiny_weights,
            "influences_only": self.cb_influences_only,
            "realtime_update": self.cb_realtime_update,
            }

    def get_saved_radio_groups(self):
        """設定を保存するラジオボタンのグループを取得する.

        Returns:
            dict[str, dict[str, QRadioButton]]: 設定ファイルのキーと、値とラジオボタンの対応。各グループの先頭が初期値
        """
        return {
            "sort": {"weight": self.rb_sort_by_weight, "name": self.rb_sort_by_name, "full_path": self.rb_sort_by_full_path},
            "edit_mode": {EDIT_SET: self.rb_edit_set, EDIT_ADD: self.rb_edit_add, EDIT_ADD_PERCENT: self.rb_edit_add_percent},
            "normalize": {NORMALIZE_ALL: self.rb_normalize_all, NORMALIZE_PARENT: self.rb_normalize_parent, NORMALIZE_CHILD: self.rb_normalize_child, NORMALIZE_SPECIFIED: self.rb_normalize_specified, NORMALIZE_NONE: self.rb_normalize_none},
            }

    def get_default_settings(self):
        """UI の設定の初期値を取得する.

        Returns:
            dict: 設定ファイルと同じ形式の初期値
        """
        settings = {key: False for key in self.get_saved_checkboxes()}
        settings["realtime_update"] = True
        settings.update({key: list(buttons)[0] for key, buttons in self.get_saved_radio_groups().items()})
        settings["display_digits"] = str(self.default_display_digits)
        settings["round_digits"] = str(self.default_round_digits)
        settings["prune_digits"] = str(self.default_prune_digits)
        settings["limit_count"] = str(self.default_limit_count)
        settings["normalize_joint"] = ""
        settings["apply_ratio"] = "1.0"
        settings["curve_sliders"] = dict(DEFAULT_CURVE_SLIDER_VALUES)

        return settings

    def apply_settings(self, settings):
        """UI に設定を反映する. 反映中は設定を保存しない.

        Args:
            settings (dict): 設定ファイルと同じ形式の設定。無いキーは変更しない
        """
        self.is_applying_settings = True

        try:
            for key, checkbox in self.get_saved_checkboxes().items():
                if key in settings:
                    checkbox.setChecked(bool(settings[key]))

            for key, buttons in self.get_saved_radio_groups().items():
                if settings.get(key) in buttons:
                    buttons[settings[key]].setChecked(True)

            if "display_digits" in settings:
                self.le_display_digits.setText(str(settings["display_digits"]))

            if "round_digits" in settings:
                self.le_round_digits.setText(str(settings["round_digits"]))

            if "prune_digits" in settings:
                self.le_prune_digits.setText(str(settings["prune_digits"]))

            if "limit_count" in settings:
                self.le_limit_count.setText(str(settings["limit_count"]))

            if "normalize_joint" in settings:
                self.le_normalize_joint.setText(str(settings["normalize_joint"]))

            if "apply_ratio" in settings:
                self.le_apply_ratio.setText(str(settings["apply_ratio"]))
                self.on_apply_ratio_edited(self.le_apply_ratio.text())

            if isinstance(settings.get("curve_sliders"), dict):
                for key in DEFAULT_CURVE_SLIDER_VALUES:
                    if key in settings["curve_sliders"]:
                        self.curve_slider_values[key] = min(max(float(settings["curve_sliders"][key]), 0.0), 1.0)

        finally:
            self.is_applying_settings = False

    def load_settings(self):
        """設定ファイルから UI の設定を読み込む. ファイルが無ければ何もしない."""
        if not os.path.exists(settings_path):

            return

        try:
            with open(settings_path, encoding="utf-8") as f:
                settings = json.load(f)

        except (OSError, ValueError) as e:
            cmds.warning("設定ファイルを読み込めません: %s" % e)

            return

        self.apply_settings(settings)

    def save_settings(self, *args):
        """UI の設定を設定ファイルに保存する. 肯定フィルタ・否定フィルタ・追加パターン・表示をロックは保存しない.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        if self.is_applying_settings:

            return

        settings = {key: checkbox.isChecked() for key, checkbox in self.get_saved_checkboxes().items()}

        for key, buttons in self.get_saved_radio_groups().items():
            settings[key] = next(value for value, button in buttons.items() if button.isChecked())

        settings["display_digits"] = self.le_display_digits.text()
        settings["round_digits"] = self.le_round_digits.text()
        settings["prune_digits"] = self.le_prune_digits.text()
        settings["limit_count"] = self.le_limit_count.text()
        settings["normalize_joint"] = self.le_normalize_joint.text()
        settings["apply_ratio"] = self.le_apply_ratio.text()
        settings["curve_sliders"] = self.curve_slider_values

        try:
            os.makedirs(os.path.dirname(settings_path), exist_ok=True)

            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=4)

        except OSError as e:
            cmds.warning("設定ファイルを保存できません: %s" % e)

    def connect_save_settings(self):
        """設定を保存する UI の変更時に設定を保存するようにする."""
        for checkbox in self.get_saved_checkboxes().values():
            checkbox.toggled.connect(self.save_settings)

        for buttons in self.get_saved_radio_groups().values():
            for button in buttons.values():
                button.toggled.connect(self.save_settings)

        self.le_display_digits.textChanged.connect(self.save_settings)
        self.le_round_digits.textChanged.connect(self.save_settings)
        self.le_prune_digits.textChanged.connect(self.save_settings)
        self.le_limit_count.textChanged.connect(self.save_settings)
        self.le_normalize_joint.textChanged.connect(self.save_settings)
        self.le_apply_ratio.textChanged.connect(self.save_settings)

    def on_reset_ui(self, *args):
        """UI を初期値に戻す. 保存しない肯定フィルタ・否定フィルタ・追加パターン・表示をロックと、スプレッドシートの列幅も戻す.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.apply_settings(self.get_default_settings())
        self.cb_lock_table.setChecked(False)
        self.le_include_pattern.setText("")
        self.le_exclude_pattern.setText("")
        self.le_add_pattern.setText("")
        self.save_settings()

        # 初期値の正規化対象は全部なので、正規化しないで None にした skinCluster を戻す
        self.restore_normalization()
        self.update_table()

        self.settings.remove("weight_column_width")
        self.restore_column_widths()

    def create_relative_table(self):
        """選択しているインフルエンスの親・子を横に並べる 1 行だけの表を作成する. 編集もセルの選択もできない.

        Returns:
            QTableWidget: ヘッダーの無い 1 行の表
        """
        table = QTableWidget(1, 0)
        table.horizontalHeader().hide()
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().hide()
        table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.NoSelection)
        table.setFocusPolicy(Qt.NoFocus)
        table.setItemDelegate(WeightTableDelegate(table))
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(lambda pos: self.on_relative_table_context_menu(table, pos))

        # 横スクロールバーの有無で高さが変わると下の表の位置が動くので、スクロールバーの分も確保しておく
        row_height = self.le_add_pattern.sizeHint().height()
        table.verticalHeader().setMinimumSectionSize(row_height)
        table.setRowHeight(0, row_height)
        table.setFixedHeight(row_height + table.horizontalScrollBar().sizeHint().height() + table.frameWidth() * 2)

        return table

    def update_relative_tables(self):
        """スプレッドシートで選択しているインフルエンスの親と子のジョイントを表示する.

        複数選択していれば、それぞれの親と子を重複を除いて並べる。
        親と子は正規化対象の親のみ・子のみと同じく、間にジョイント以外のノードがあっても辿る。
        """
        parents = []
        children = []

        for influence in self.get_selected_influences():
            for path in cmds.ls(influence, long=True):
                parents.extend(_get_ancestor_joints(path)[:1])
                children.extend(_get_child_joints(path))

        self.set_relative_table_joints(self.parent_table, list(dict.fromkeys(parents)))
        self.set_relative_table_joints(self.child_table, list(dict.fromkeys(children)))

    def set_relative_table_joints(self, table, paths):
        """親・子の表にジョイントを並べる.

        表示しているオブジェクトのどれにもバインドされていないジョイントのセルは暗いピンク、一部にだけバインドされているジョイントのセルは明るいピンクにする。
        すべてにバインド済みで平均ウェイトが 0 なら文字を暗い水色にする。

        Args:
            table (QTableWidget): 親・子の表
            paths (list[str]): 並べるジョイントのフルパス
        """
        table.clearContents()
        table.setColumnCount(len(paths))

        metrics = table.fontMetrics()
        padding = metrics.horizontalAdvance("00")

        for column_index, path in enumerate(paths):
            # スプレッドシートのインフルエンス名 (partialPathName) と揃えるため、cmds.ls で一意な最短名にする
            name = cmds.ls(path)[0]
            item = QTableWidgetItem(name)
            item.setData(JOINT_PATH_ROLE, path)

            if self.table_targets:
                if name not in self.average_weight_by_name:
                    item.setBackground(QColor(self.unbound_row_color))
                elif name in self.missing_objects_by_influence:
                    item.setBackground(QColor(self.partially_bound_color))
                    item.setForeground(QColor(self.partially_bound_text_color))
                elif self.average_weight_by_name[name] == 0.0:
                    item.setForeground(QColor(self.zero_weight_text_color))

            table.setItem(0, column_index, item)
            table.setColumnWidth(column_index, metrics.horizontalAdvance(name) + padding)

    def on_relative_table_context_menu(self, table, pos):
        """親・子の表のセルのコンテキストメニューを表示する.

        一番上には、セルのジョイントの名前をコピーする項目を表示する。
        表示しているオブジェクトのどれにもバインドされていないジョイントのセルなら、ほかはインフルエンスを追加する項目だけを表示する。
        それ以外なら、スプレッドシートとシーンで選択する項目と正規化対象に指定する項目を表示する。一部にだけバインドされているジョイントなら、インフルエンスを追加する項目も加える。
        表示しているオブジェクトにバインド済みでウェイトが 0 なら、微細なウェイト値を付与する項目も加える。

        Args:
            table (QTableWidget): 右クリックした表
            pos (QPoint): 右クリックした位置。表のビューポート座標
        """
        item = table.itemAt(pos)

        if item is None:

            return

        name = item.text()
        path = item.data(JOINT_PATH_ROLE)
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)

        copy_action = menu.addAction("名前をコピー")
        copy_action.triggered.connect(lambda *args: self.copy_influence_names([name]))

        is_unbound = bool(self.table_targets) and name not in self.average_weight_by_name

        if is_unbound or name in self.missing_objects_by_influence:
            add_influence_action = menu.addAction(self.get_add_influence_label())
            add_influence_action.triggered.connect(lambda *args: self.add_relative_influence(path))

        if not is_unbound:
            select_influence_action = menu.addAction("インフルエンスを選択")
            select_influence_action.triggered.connect(lambda *args: self.select_table_influence(name))
            select_joint_action = menu.addAction("シーンで選択")
            select_joint_action.triggered.connect(lambda *args: self.select_scene_joint(path))
            specify_action = menu.addAction("正規化対象に指定")
            specify_action.triggered.connect(lambda *args: self.specify_normalize_joint(name))

            if self.table_targets and self.average_weight_by_name[name] == 0.0:
                tiny_weight_action = menu.addAction("微細なウェイト値を付与")
                tiny_weight_action.triggered.connect(lambda *args: self.set_tiny_weight(name))

        menu.popup(table.viewport().mapToGlobal(pos))

    def select_table_influence(self, influence):
        """スプレッドシートでインフルエンスだけを選択する. 表示していなければ、選択したインフルエンスとして表に加わる.

        Args:
            influence (str): 選択するインフルエンス名
        """
        self.selected_cells = {(influence, 0)}
        self.update_table()

    def select_scene_joint(self, joint):
        """シーンでジョイントを置き換え選択する.

        Args:
            joint (str): 選択するジョイントのフルパス
        """
        if cmds.objExists(joint):
            cmds.select(joint, replace=True)

    @deco.undo_chunk
    def set_tiny_weight(self, influence):
        """表示しているオブジェクトの表の対象頂点で、インフルエンスに TINY_WEIGHT のウェイトを設定する.

        対象頂点は表の平均と同じで、頂点を選択していなければ全頂点。
        インフルエンスを持たないオブジェクトは編集しない。
        ウェイトを持たせることが目的なので、正規化対象の UI によらず他のインフルエンスから比率で引く。丸めもしない。

        Args:
            influence (str): ウェイトを設定するインフルエンス名
        """
        if is_influence_locked(influence):
            cmds.warning("%s がロックされているため編集しません" % influence)

            return

        for obj, vertex_indices in self.get_skinned_table_targets():
            if not self.filter_bound_influences(obj, [influence]):
                continue

            if vertex_indices is None:
                vertex_indices = list(range(cmds.polyEvaluate(obj, vertex=True)))

            edit_weights(obj, vertex_indices, [influence], EDIT_SET, TINY_WEIGHT, NORMALIZE_ALL, False)

        self.update_table()

    def filter_bound_influences(self, obj, influences):
        """オブジェクトにバインドされているインフルエンスだけを取り出す.

        Args:
            obj (str): skinCluster を持つメッシュのトランスフォーム
            influences (list[str]): インフルエンス名

        Returns:
            list[str]: バインドされているインフルエンス名
        """
        bound_paths = set(_get_bound_paths(obj))

        return [influence for influence in influences if bound_paths.intersection(cmds.ls(influence, long=True))]

    def get_add_influence_label(self):
        """インフルエンスを追加するメニュー項目の名前を取得する.

        Returns:
            str: 表示しているオブジェクトの数に応じた項目名
        """
        return "すべてのオブジェクトにインフルエンスを追加" if len(self.table_targets) > 1 else "インフルエンスを追加"

    def add_influences_to_targets(self, influences):
        """表示しているオブジェクトのうち、インフルエンスを持たないものすべてにウェイト 0 で追加し、表を更新する. 既存のウェイトは変更しない.

        Args:
            influences (list[str]): 追加するインフルエンス名。シーンに存在すること
        """
        for obj, _ in self.get_skinned_table_targets():
            bound_influences = self.filter_bound_influences(obj, influences)
            missing = [influence for influence in influences if influence not in bound_influences]

            if missing:
                _add_influences(_get_skincluster(obj), missing)

        self.update_table()

    @deco.undo_chunk
    def add_relative_influence(self, joint):
        """親・子の表のジョイントを、表示しているオブジェクトのうち持たないものすべてにウェイト 0 で追加する. 既存のウェイトは変更しない.

        Args:
            joint (str): 追加するジョイントのフルパス
        """
        if cmds.objExists(joint):
            self.add_influences_to_targets([joint])

    def create_separator(self):
        """グループの区切りの水平線を作成する.

        Returns:
            QFrame: 水平線
        """
        separator = QFrame()
        separator.setFrameShape(QFrame.HLine)
        separator.setFrameShadow(QFrame.Sunken)

        return separator

    def get_edit_mode(self):
        """ラジオボタンで選んでいる編集モードを取得する.

        Returns:
            str: EDIT_SET / EDIT_ADD / EDIT_ADD_PERCENT
        """
        if self.rb_edit_add.isChecked():

            return EDIT_ADD

        if self.rb_edit_add_percent.isChecked():

            return EDIT_ADD_PERCENT

        return EDIT_SET

    def get_normalize_mode(self):
        """ラジオボタンで選んでいる正規化対象を取得する.

        Returns:
            str: NORMALIZE_ALL / NORMALIZE_PARENT / NORMALIZE_CHILD / NORMALIZE_SPECIFIED / NORMALIZE_NONE
        """
        if self.rb_normalize_parent.isChecked():

            return NORMALIZE_PARENT

        if self.rb_normalize_child.isChecked():

            return NORMALIZE_CHILD

        if self.rb_normalize_specified.isChecked():

            return NORMALIZE_SPECIFIED

        if self.rb_normalize_none.isChecked():

            return NORMALIZE_NONE

        return NORMALIZE_ALL

    def get_unbound_normalize_joint(self):
        """正規化対象の指定に入力しているジョイントがバインドされていないオブジェクトが、表示しているオブジェクトにあれば取得する.

        Returns:
            tuple[str, bool]: (ジョイントのフルパス, 表示しているオブジェクトのどれかにはバインドされていれば True)。
                すべてにバインド済みか、ジョイントを 1 つに特定できないか、表示しているオブジェクトが無ければ (None, False)
        """
        name = self.le_normalize_joint.text().strip()
        targets = self.get_skinned_table_targets() if name else []

        if not targets:

            return None, False

        joints = _find_joints(name)

        if len(joints) != 1:

            return None, False

        bound_states = [joints[0] in _get_bound_paths(obj) for obj, _ in targets]

        return (None, False) if all(bound_states) else (joints[0], any(bound_states))

    def update_normalize_joint_color(self, *args):
        """正規化対象の指定に入力しているジョイントが存在しなければエディットボックスを暗い赤、どのオブジェクトにもバインドされていなければ暗いピンク、一部にだけバインドされていれば明るいピンクにする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        name = self.le_normalize_joint.text().strip()

        joint, is_partially_bound = self.get_unbound_normalize_joint()

        if name and not _find_joints(name):
            style = "background-color: %s;" % self.missing_joint_color
        elif is_partially_bound:
            style = "background-color: %s; color: %s;" % (self.partially_bound_color, self.partially_bound_text_color)
        elif joint:
            style = "background-color: %s;" % self.unbound_row_color
        else:
            style = ""

        if self.le_normalize_joint.styleSheet() != style:
            self.le_normalize_joint.setStyleSheet(style)

    def on_normalize_joint_context_menu(self, pos):
        """正規化対象の指定のエディットボックスのコンテキストメニューを表示する.

        入力しているジョイントがバインドされていないオブジェクトがあれば、インフルエンスを追加する項目だけを表示する。それ以外ではメニューを出さない。

        Args:
            pos (QPoint): 右クリックした位置。エディットボックスの座標
        """
        if not self.get_unbound_normalize_joint()[0]:

            return

        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        add_influence_action = menu.addAction(self.get_add_influence_label())
        add_influence_action.triggered.connect(self.on_add_normalize_joint)
        menu.popup(self.le_normalize_joint.mapToGlobal(pos))

    @deco.undo_chunk
    def on_add_normalize_joint(self, *args):
        """正規化対象の指定に入力しているジョイントを、表示しているオブジェクトのうち持たないものすべてにウェイト 0 で追加する. 既存のウェイトは変更しない.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        joint, _ = self.get_unbound_normalize_joint()

        if joint:
            self.add_influences_to_targets([joint])

    def on_normalize_mode_changed(self, *args):
        """正規化対象の切り替え.

        正規化しないに切り替えたら、編集時に skinCluster の正規化を None にすることをユーザーに伝える。
        それ以外に切り替えたら、正規化を None にした skinCluster を Interactive に戻す。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        if self.rb_normalize_none.isChecked():
            cmds.confirmDialog(
                title=window_name,
                message="編集する skinCluster の Normalize Weights を None に変更します。\n正規化対象を戻すと Interactive に戻します。",
                button=["OK"]
                )

            return

        self.restore_normalization()

    def reset_normalize_mode_for(self, obj):
        """正規化しないを選んでいて、オブジェクトの skinCluster の正規化が None 以外なら、正規化対象を全部に戻す.

        skinCluster の正規化は変更しない。正規化対象を全部に戻したので、None にした skinCluster は Interactive に戻す。

        Args:
            obj (str): skinCluster を持つメッシュのトランスフォーム
        """
        if self.get_normalize_mode() != NORMALIZE_NONE:

            return

        skincluster = _get_skincluster(obj)

        if cmds.getAttr(skincluster + ".normalizeWeights") == 0:

            return

        self.rb_normalize_all.setChecked(True)
        print("%s の Normalize Weights が None ではないため、正規化対象を全部に戻しました" % skincluster)
        self.restore_normalization()

    def restore_normalization(self):
        """正規化しないで編集するために Normalize Weights を None にした skinCluster を Interactive に戻す."""
        for skincluster in self.unnormalized_skinclusters:
            if cmds.objExists(skincluster):
                cmds.setAttr(skincluster + ".normalizeWeights", 1)
                print("%s の Normalize Weights を Interactive に戻しました" % skincluster)

        self.unnormalized_skinclusters = set()

    def on_edit_value(self, value):
        """値ボタンのハンドラ. Add / Add% では Shift クリックでマイナスにする.

        Args:
            value (float): ボタンの値
        """
        mode = self.get_edit_mode()

        if mode != EDIT_SET and QApplication.keyboardModifiers() & Qt.ShiftModifier:
            value = -value

        self.apply_edit(mode, value, self.get_selected_influences())

    def on_table_item_changed(self, item):
        """スプレッドシートのウェイトのセルを書き換えたら、その値で Set する.

        書き換えたセルの行が表の選択に含まれていれば、選択しているすべてのインフルエンスにその値を Set する。
        1 より大きい値は百分率として扱う (56 なら 0.56)。
        正規化対象と編集後の Round は UI に従う。

        Args:
            item (QTableWidgetItem): 書き換えられたセル
        """
        if item.column() != 1 or item.row() == 0:

            return

        influence_item = self.table.item(item.row(), 0)
        influence = influence_item.text() if influence_item else ""

        try:
            value = float(item.text())
        except ValueError:
            value = None

        if value is not None and value > 1:
            value /= 100

        selected_influences = self.get_selected_influences()
        influences = selected_influences if influence in selected_influences else [influence]

        # シグナルの処理中に表を作り直すと書き換え中のセルが消えるので、処理を後回しにする
        if influence and value is not None:
            QTimer.singleShot(0, lambda: self.apply_edit(EDIT_SET, value, influences))
        else:
            QTimer.singleShot(0, self.update_table)

    @deco.undo_chunk
    def apply_edit(self, mode, value, influences):
        """選択頂点で指定したインフルエンスのウェイトを編集し、表を更新する.

        オブジェクトだけを選択している場合は全頂点を編集する。
        ソフト選択が有効なら、ソフト選択の頂点も編集し、編集結果をソフト選択の影響度で編集前のウェイトと混ぜる。
        複数のオブジェクトを選択していれば、それぞれで編集する。
        表でウェイトが空欄のインフルエンス（表示しているオブジェクトのどれにもバインドされていないもの）は編集しない。
        一部のオブジェクトにだけバインドされているインフルエンスは、持っているオブジェクトだけで編集する。
        「微細ウェイトを残す」は Round 以外の編集モードで UI に従う。

        Args:
            mode (str): 編集モード。EDIT_SET / EDIT_ADD / EDIT_ADD_PERCENT / EDIT_ROUND
            value (float): 設定・加算する値
            influences (list[str]): 編集するインフルエンス名
        """
        targets = get_selected_targets()
        edit_targets = get_edit_targets(targets)

        if not edit_targets:
            self.update_table()

            return

        influences = [influence for influence in influences if influence not in self.unbound_influences]

        if not influences:

            return

        normalize_mode = self.get_normalize_mode()
        normalize_joint = self.le_normalize_joint.text().strip()
        keep_tiny_weights = self.cb_keep_tiny_weights.isChecked() and mode != EDIT_ROUND

        # 全頂点を編集するときはソフト選択を考慮しない
        objects_with_vertices = [obj for obj, vertex_indices in targets if vertex_indices is not None]
        soft_weights_by_object = get_soft_selection_weights()
        any_limited = False
        any_undistributed = False
        edited_weights_by_object = {}

        for obj, vertex_indices in edit_targets:
            # 編集しないオブジェクトも揃えないと、表の更新で正規化対象が全部に戻る
            self.disable_normalization_if_needed(obj)
            bound_influences = self.filter_bound_influences(obj, influences)

            if not bound_influences:
                continue

            blend_ratios = None
            soft_weights = soft_weights_by_object.get(obj)

            if soft_weights and obj in objects_with_vertices:
                vertex_indices, blend_ratios = _merge_soft_selection(vertex_indices, soft_weights)

            limited, undistributed, edited_weights = edit_weights(
                obj,
                vertex_indices,
                bound_influences,
                mode,
                value,
                normalize_mode,
                self.cb_round_after_edit.isChecked(),
                normalize_joint,
                blend_ratios,
                round_digits=self.get_round_digits(),
                keep_tiny_weights=keep_tiny_weights
                )
            any_limited = any_limited or limited
            any_undistributed = any_undistributed or undistributed
            edited_weights_by_object[obj] = edited_weights

        self.warn_edit_result(any_limited, any_undistributed, normalize_mode, normalize_joint, keep_tiny_weights)
        self.update_table(selection=targets, edited_weights=edited_weights_by_object)

    def warn_edit_result(self, limited, undistributed, normalize_mode, normalize_joint, keep_tiny_weights=False):
        """edit_weights で編集しきれなかった頂点があれば警告を出す.

        Args:
            limited (bool): やり取りする相手のウェイトが足りずに増やせなかった頂点があれば True
            undistributed (bool): 複数の子のウェイトがすべて 0 で減らせなかった頂点があれば True
            normalize_mode (str): 編集したときの正規化対象
            normalize_joint (str): 編集したときの正規化対象の指定のジョイント名
            keep_tiny_weights (bool, optional): 微細ウェイトを残して編集したなら True. Defaults to False.
        """
        if limited:
            partner_label = {NORMALIZE_PARENT: "親", NORMALIZE_CHILD: "子", NORMALIZE_SPECIFIED: normalize_joint}[normalize_mode]
            limit_label = "%s以下" % TINY_WEIGHT if keep_tiny_weights else "0"
            cmds.warning("%sのウェイトが%sのためこれ以上増やせません。" % (partner_label, limit_label))

        if undistributed:
            cmds.warning("子のウェイトがすべて0の頂点は、配分先が決まらないため減らせません。")

    def open_levels_dialog(self, influences):
        """現在の選択頂点を対象にしたレベル補正ダイアログを開く.

        既に開いていれば、確定せずに閉じてから開き直す。skinCluster を持つメッシュを選択していなければ開かない。

        Args:
            influences (list[str]): ダイアログのリストで選択しておくインフルエンス名
        """
        if self.levels_dialog is not None:
            self.levels_dialog.reject()

        dialog = LevelsDialog(self, self.on_levels_dialog_closed, self)

        if not dialog.acquire(cmds.ls(influences, long=True) if influences else []):
            dialog.deleteLater()

            return

        self.levels_dialog = dialog
        dialog.show()

    def on_levels_dialog_closed(self):
        """レベル補正ダイアログを閉じたら、ダイアログを手放して表を更新する."""
        self.levels_dialog = None
        self.update_table()

    def apply_levels(self, targets, influences, levels, undoable):
        """保持しておいたウェイトにレベル補正をかけて書き込む. 正規化対象・ロック・編集後にRound は UI に従う.

        一部のオブジェクトにだけバインドされているインフルエンスは、持っているオブジェクトだけで編集する。

        Args:
            targets (list[tuple[str, list[int], tuple[list[str], om.MDoubleArray]]]): (skinCluster を持つメッシュのトランスフォーム, 対象の頂点のインデックス,
                レベル補正をかける前のウェイト (_backup_weights の返り値)) のリスト
            influences (list[str]): レベル補正をかけるインフルエンスのフルパス
            levels (tuple[float, float, float, float, float]): DEFAULT_LEVELS と同じ並びのレベル補正の値
            undoable (bool): False なら Undo できない書き込みにする

        Returns:
            tuple[bool, bool]: (やり取りする相手のウェイトが足りずに増やせなかった頂点があれば True, 複数の子のウェイトがすべて 0 で減らせなかった頂点があれば True)
        """
        normalize_mode = self.get_normalize_mode()
        normalize_joint = self.le_normalize_joint.text().strip()
        round_weights = self.cb_round_after_edit.isChecked()
        any_limited = False
        any_undistributed = False

        for obj, vertex_indices, base_weights in targets:
            # 編集しないオブジェクトも揃えないと、表の更新で正規化対象が全部に戻る
            self.disable_normalization_if_needed(obj)
            bound_influences = self.filter_bound_influences(obj, influences)

            if not bound_influences:
                continue

            limited, undistributed, _ = edit_weights(
                obj,
                vertex_indices,
                bound_influences,
                EDIT_LEVELS,
                levels,
                normalize_mode,
                round_weights,
                normalize_joint,
                base_weights=base_weights,
                undoable=undoable,
                round_digits=self.get_round_digits()
                )
            any_limited = any_limited or limited
            any_undistributed = any_undistributed or undistributed

        return any_limited, any_undistributed

    def restore_levels(self, targets, influences):
        """Undo に記録せずに書き込んだレベル補正を、保持しておいたウェイトに記録せず戻す. レベル補正をかけていないオブジェクトには書き込まない.

        Args:
            targets (list[tuple[str, list[int], tuple[list[str], om.MDoubleArray]]]): apply_levels に渡したものと同じ形式のリスト
            influences (list[str]): レベル補正をかけたインフルエンスのフルパス
        """
        with _without_undo():
            for obj, vertex_indices, base_weights in targets:
                if self.filter_bound_influences(obj, influences):
                    _restore_weights(obj, base_weights, vertex_indices)

    @deco.undo_chunk
    def commit_levels(self, targets, influences, levels):
        """レベル補正を Undo できる形で書き込む.

        スライダー操作中に Undo に記録せず書き込んだウェイトを、保持しておいたウェイトに記録せず戻してから書き込むので、
        Undo すると保持しておいたウェイトに戻る。

        Args:
            targets (list[tuple[str, list[int], tuple[list[str], om.MDoubleArray]]]): apply_levels に渡すものと同じ形式のリスト
            influences (list[str]): レベル補正をかけるインフルエンスのフルパス
            levels (tuple[float, float, float, float, float]): DEFAULT_LEVELS と同じ並びのレベル補正の値
        """
        self.restore_levels(targets, influences)
        limited, undistributed = self.apply_levels(targets, influences, levels, True)
        self.warn_edit_result(limited, undistributed, self.get_normalize_mode(), self.le_normalize_joint.text().strip())
        self.update_table()

    def on_soft_select_curve(self, *args):
        """ソフト選択のカーブ設定ダイアログを開く. 既に開いていれば前面に出す.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        if self.curve_dialog is None:
            self.curve_dialog = SoftSelectCurveDialog(self.curve_slider_values, self.on_curve_dialog_closed, self)
            self.curve_dialog.show()
        else:
            self.curve_dialog.raise_()
            self.curve_dialog.activateWindow()

    def on_curve_dialog_closed(self, slider_values):
        """ソフト選択のカーブ設定ダイアログのスライダーの値を記憶して保存する.

        Args:
            slider_values (dict[str, float]): DEFAULT_CURVE_SLIDER_VALUES と同じキーのスライダーの値
        """
        self.curve_slider_values = slider_values
        self.curve_dialog = None
        self.save_settings()

    def disable_normalization_if_needed(self, obj):
        """正規化対象が正規化しないなら、skinCluster の Normalize Weights を None にして記録する.

        Args:
            obj (str): skinCluster を持つメッシュのトランスフォーム
        """
        if self.get_normalize_mode() != NORMALIZE_NONE:

            return

        skincluster = _get_skincluster(obj)

        if cmds.getAttr(skincluster + ".normalizeWeights") != 0:
            cmds.setAttr(skincluster + ".normalizeWeights", 0)
            self.unnormalized_skinclusters.add(skincluster)

    def on_round(self, *args):
        """選択頂点で選択インフルエンスのウェイトを丸める. 正規化対象は UI に従う.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.apply_edit(EDIT_ROUND, 0.0, self.get_selected_influences())

    @deco.undo_chunk
    def on_prune(self, *args):
        """選択頂点で、Prune の桁数で表せる最小の値より小さいウェイトを 0 にする. 正規化しない以外なら正規化する.

        オブジェクトだけを選択している場合は全頂点を対象にする。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        targets = get_edit_targets()

        if not targets:

            return

        for obj, vertex_indices in targets:
            self.disable_normalization_if_needed(obj)
            prune_weights(obj, vertex_indices, self.get_normalize_mode() != NORMALIZE_NONE, self.get_prune_digits())

        self.update_table()

    @deco.undo_chunk
    def on_limit(self, *args):
        """選択頂点で、ウェイトを持つインフルエンスの数を Limit の数以内に収める. 正規化しない以外なら正規化する.

        オブジェクトだけを選択している場合は全頂点を対象にする。
        Shift クリックではウェイトを変更せず、Limit の数を超えている頂点を選択する。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        targets = get_edit_targets()

        if not targets:

            return

        if QApplication.keyboardModifiers() & Qt.ShiftModifier:
            over_limit_indices = {obj: get_over_limit_vertices(obj, vertex_indices, self.get_limit_count()) for obj, vertex_indices in targets}

            if any(over_limit_indices.values()):
                self.select_vertices(over_limit_indices)
            else:
                cmds.warning("インフルエンス数が %d を超えている頂点はありません" % self.get_limit_count())

            return

        exceeded_count = 0

        for obj, vertex_indices in targets:
            self.disable_normalization_if_needed(obj)
            exceeded_count += limit_influences(obj, vertex_indices, self.get_normalize_mode() != NORMALIZE_NONE, self.get_limit_count())

        if exceeded_count:
            cmds.warning("ロックされているインフルエンスがあるため、%d 点の頂点を制限数以内に収められませんでした" % exceeded_count)

        self.update_table()

    @deco.undo_chunk
    def on_normalize(self, *args):
        """選択頂点のウェイトを正規化する.

        オブジェクトだけを選択している場合は全頂点を対象にする。
        Shift クリックではウェイトを変更せず、ウェイトの合計が 1.0 でない頂点を選択する。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        targets = get_edit_targets()

        if not targets:

            return

        if QApplication.keyboardModifiers() & Qt.ShiftModifier:
            unnormalized_indices = {obj: get_unnormalized_vertices(obj, vertex_indices) for obj, vertex_indices in targets}

            if any(unnormalized_indices.values()):
                self.select_vertices(unnormalized_indices)
            else:
                cmds.warning("ウェイトの合計が 1.0 でない頂点はありません")

            return

        for obj, vertex_indices in targets:
            normalize_weights(obj, vertex_indices)

        self.update_table()

    def get_display_digits(self):
        """表示桁のエディットボックスの値を取得する.

        Returns:
            int: 表示する小数点以下の桁数。空欄なら既定値
        """
        text = self.le_display_digits.text()

        return int(text) if text else self.default_display_digits

    def get_round_digits(self):
        """Round の桁数のエディットボックスの値を取得する.

        Returns:
            int: 丸めで残す小数点以下の桁数。空欄なら既定値
        """
        text = self.le_round_digits.text()

        return int(text) if text else self.default_round_digits

    def get_prune_digits(self):
        """Prune の桁数のエディットボックスの値を取得する.

        Returns:
            int: 残す最小のウェイトを表す小数点以下の桁数。空欄なら既定値
        """
        text = self.le_prune_digits.text()

        # 入力途中の 0 はバリデーターを通る
        return max(int(text), self.min_prune_digits) if text else self.default_prune_digits

    def get_limit_count(self):
        """Limit で残すインフルエンス数のエディットボックスの値を取得する.

        Returns:
            int: 残すインフルエンス数。空欄なら既定値
        """
        text = self.le_limit_count.text()

        # 入力途中の 0 はバリデーターを通る
        return max(int(text), self.min_limit_count) if text else self.default_limit_count

    def set_table_rows(self, object_name, rows, unbound_influences=(), uniform_by_name=None, missing_objects_by_influence=None, object_tooltip=""):
        """スプレッドシートの内容を設定する.

        1 行目は見出しで、左上にオブジェクト名、右は空欄にし、編集できないようにする。
        2 行目以降に rows を並べる。rows が空なら空欄の行を 1 行置く。
        1 列目のインフルエンス名は空欄の行も含めて編集できないようにする。
        2 列目のウェイトも空欄なら編集できないようにする。
        ロックされているインフルエンスの行はグレーにする。
        表示しているオブジェクトのどれにもバインドされていないインフルエンスの行は暗いピンク、一部にだけバインドされているインフルエンスの行は明るいピンクにする。ロックより優先する。
        2 列目のウェイトには、全頂点のウェイトが一致しているか平均値かを示すマークを付ける。
        セルの選択は解除する。

        Args:
            object_name (str): 左上に表示するオブジェクト名
            rows (list[tuple[str, str]]): (インフルエンス名, 平均ウェイト) のリスト
            unbound_influences (set[str], optional): 表示しているオブジェクトのどれにもバインドされていないインフルエンス名. Defaults to ().
            uniform_by_name (dict[str, bool], optional): インフルエンス名をキー、全頂点のウェイトが一致しているかを値とする辞書。含まれないインフルエンスにはマークを付けない. Defaults to None.
            missing_objects_by_influence (dict[str, list[str]], optional): 表示しているオブジェクトの一部にだけバインドされているインフルエンス名をキー、それを持たないオブジェクトを値とする辞書. Defaults to None.
            object_tooltip (str, optional): 左上のツールチップ. Defaults to "".
        """
        self.unbound_influences = set(unbound_influences)
        self.missing_objects_by_influence = missing_objects_by_influence or {}

        # 書き換えたセルの処理 (itemChanged) が内容の設定で呼ばれないようにする
        self.table.blockSignals(True)
        self.table.clearContents()

        # 行の位置で選択が残ると、並び替わった後に別のインフルエンスを選択していることになる
        self.table.clearSelection()
        self.table.setRowCount(1 + max(len(rows), 1))

        for column_index, text in enumerate((object_name, "")):
            item = QTableWidgetItem(text)
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            item.setBackground(QColor(self.header_row_color))
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            self.table.setItem(0, column_index, item)

        self.table.item(0, 0).setToolTip(object_tooltip)

        for row_index in range(1, self.table.rowCount()):
            item = QTableWidgetItem("")
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row_index, 0, item)

        for row_index, (influence, weight) in enumerate(rows, start=1):
            self.table.item(row_index, 0).setText(influence)
            weight_item = QTableWidgetItem(weight)

            if uniform_by_name and influence in uniform_by_name:
                weight_item.setData(UNIFORM_ROLE, uniform_by_name[influence])

            # 空欄のウェイトはバインドされていないか表示するオブジェクトが無いので、編集する値が無い
            if not weight:
                weight_item.setFlags(weight_item.flags() & ~Qt.ItemIsEditable)

            self.table.setItem(row_index, 1, weight_item)

            missing_objects = self.missing_objects_by_influence.get(influence)

            if influence in self.unbound_influences:
                row_color = self.unbound_row_color
            elif missing_objects:
                row_color = self.partially_bound_color
            elif is_influence_locked(influence):
                row_color = self.locked_row_color
            else:
                continue

            for column_index in range(self.table.columnCount()):
                item = self.table.item(row_index, column_index)
                item.setBackground(QColor(row_color))

                # バインドされていないことが選択中でも分かるようにする
                if influence in self.unbound_influences or missing_objects:
                    item.setData(KEEP_BACKGROUND_ROLE, True)

                if missing_objects:
                    item.setForeground(QColor(self.partially_bound_text_color))
                    item.setToolTip("このインフルエンスを持たないオブジェクト:\n%s" % "\n".join(missing_objects))

        self.table.blockSignals(False)

    def get_selected_influences(self):
        """スプレッドシートで選択しているセルの行のインフルエンス名を取得する.

        インフルエンス名のセルとウェイト値のセルのどちらを選択していても、その行のインフルエンスとする。

        Returns:
            list[str]: 選択しているインフルエンス名。見出し行と空欄は含まない
        """
        rows = sorted(set(index.row() for index in self.table.selectedIndexes() if index.row() > 0))

        return [self.table.item(row, 0).text() for row in rows if self.table.item(row, 0) and self.table.item(row, 0).text()]

    def on_table_selection_changed(self):
        """スプレッドシートの選択をツール内で保持する選択に反映する.

        選択を外したインフルエンスは、ウェイトが 0 などで表から消える場合があるので表を作り直す。
        """
        selected_cells = set()

        for index in self.table.selectedIndexes():
            item = self.table.item(index.row(), 0)

            if index.row() > 0 and item and item.text():
                selected_cells.add((item.text(), index.column()))

        deselected_influences = set(influence for influence, _ in self.selected_cells) - set(influence for influence, _ in selected_cells)
        self.selected_cells = selected_cells
        self.update_relative_tables()

        if deselected_influences:
            QTimer.singleShot(0, self.update_table_after_mouse_release)

    def update_table_after_mouse_release(self):
        """マウスのボタンを離してから表を作り直す."""
        # ドラッグで範囲選択している途中に表を作り直すと選択操作が途切れるので、離すまで待つ
        if QApplication.mouseButtons() != Qt.NoButton:
            QTimer.singleShot(50, self.update_table_after_mouse_release)

            return

        self.update_table()

    def on_table_context_menu(self, pos):
        """スプレッドシートのコンテキストメニューを表示する.

        一番上には、選択しているインフルエンスの名前をコピーする項目を表示する。選択していなければ右クリックした行のインフルエンスを対象にし、
        どちらも無ければ表示しない。
        表でインフルエンスを選択していれば、選択しているインフルエンスを対象にした項目を表示する。
        選択していなければ、インフルエンスのロックをすべて解除する項目だけを表示する。
        表示しているオブジェクトのどれにもバインドされていないインフルエンスの行を右クリックしたら、インフルエンスを追加する項目だけを表示する。
        一部にだけバインドされているインフルエンスの行なら、インフルエンスを追加する項目も加える。

        Args:
            pos (QPoint): 右クリックした位置。スプレッドシートのビューポート座標
        """
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)

        clicked_item = self.table.itemAt(pos)
        clicked_influence_item = self.table.item(clicked_item.row(), 0) if clicked_item and clicked_item.row() > 0 else None
        copy_influences = self.get_selected_influences()

        if not copy_influences and clicked_influence_item and clicked_influence_item.text():
            copy_influences = [clicked_influence_item.text()]

        if copy_influences:
            copy_action = menu.addAction("名前をコピー")
            copy_action.triggered.connect(lambda *args: self.copy_influence_names(copy_influences))

        is_unbound = clicked_influence_item is not None and clicked_influence_item.text() in self.unbound_influences

        if is_unbound or (clicked_influence_item and clicked_influence_item.text() in self.missing_objects_by_influence):
            add_influence_action = menu.addAction(self.get_add_influence_label())
            add_influence_action.triggered.connect(self.on_add_unbound_influences)

        if is_unbound:
            menu.popup(self.table.viewport().mapToGlobal(pos))

            return

        if not self.get_selected_influences():
            unlock_all_action = menu.addAction("インフルエンスのロックをすべて解除")
            unlock_all_action.triggered.connect(self.on_unlock_all_influences)
            menu.popup(self.table.viewport().mapToGlobal(pos))

            return

        select_action = menu.addAction("ジョイントを選択")
        select_action.triggered.connect(self.on_select_influences)
        select_vertices_action = menu.addAction("影響頂点を選択")
        select_vertices_action.triggered.connect(self.on_select_influenced_vertices)
        zero_unselected_action = menu.addAction("非選択頂点を0にする")
        zero_unselected_action.triggered.connect(self.on_zero_unselected_vertices)
        lock_selected_action = menu.addAction("選択インフルエンスをロック")
        lock_selected_action.triggered.connect(self.on_lock_selected_influences)
        lock_unselected_action = menu.addAction("非選択インフルエンスをロック")
        lock_unselected_action.triggered.connect(self.on_lock_unselected_influences)
        replace_action = menu.addAction("インフルエンスの置換")
        replace_action.triggered.connect(self.on_replace_influences)
        levels_action = menu.addAction("レベル補正")
        levels_action.triggered.connect(self.on_levels_from_table)

        # 表示しているオブジェクトのウェイトや頂点を扱う項目は、オブジェクトが無ければ実行できない
        if not self.table_targets:
            for action in (select_vertices_action, zero_unselected_action, lock_unselected_action, replace_action, levels_action):
                action.setEnabled(False)

        # 指定できるのは 1 つなので、選択ではなく右クリックした行のジョイントを対象にする
        if clicked_influence_item and _find_joints(clicked_influence_item.text()):
            clicked_influence = clicked_influence_item.text()
            specify_action = menu.addAction("正規化対象に指定")
            specify_action.triggered.connect(lambda *args: self.specify_normalize_joint(clicked_influence))

        menu.popup(self.table.viewport().mapToGlobal(pos))

    def copy_influence_names(self, influences):
        """インフルエンスのノード名 (パスを除いた名前) を、1 行に 1 つずつクリップボードにコピーする.

        Args:
            influences (list[str]): インフルエンス名
        """
        QApplication.clipboard().setText("\n".join(nu.get_basename(influence) for influence in influences))

    def specify_normalize_joint(self, joint):
        """正規化対象を指定に切り替え、ジョイントをエディットボックスに入れる.

        Args:
            joint (str): 正規化対象に指定するジョイント名
        """
        self.le_normalize_joint.setText(joint)
        self.rb_normalize_specified.setChecked(True)
        self.on_normalize_mode_changed()

    def on_replace_influences(self, *args):
        """表示しているオブジェクトで、スプレッドシートで選択しているインフルエンスを置換前に入れたインフルエンスの置換ダイアログを開く.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        targets = self.get_skinned_table_targets()

        if not targets:
            cmds.warning("skinCluster を持つメッシュが表示されていません")

            return

        influences = [influence for influence in self.get_selected_influences() if influence not in self.unbound_influences]
        dialog = ReplaceInfluenceDialog(targets, influences, self.move_influence_weights, self)
        dialog.show()

    @deco.undo_chunk
    def move_influence_weights(self, targets, pairs):
        """インフルエンスの置換ダイアログで指定したとおりにウェイトを移し、表を更新する.

        移し元を持たないオブジェクトでは、その組を移さない。移し元を持ち移し先を持たないオブジェクトには、移し先を追加してから移す。

        Args:
            targets (list[tuple[str, list[int]]]): (ウェイトを移すメッシュのトランスフォーム, 対象の頂点のインデックス) のリスト。頂点が None なら全頂点
            pairs (list[tuple[str, str]]): (移し元, 移し先) のインフルエンスのフルパス
        """
        for obj, vertex_indices in targets:
            bound_paths = _get_bound_paths(obj)
            bound_pairs = [(source, target) for source, target in pairs if source in bound_paths]
            missing = list(dict.fromkeys(target for _, target in bound_pairs if target not in bound_paths))

            if missing:
                _add_influences(_get_skincluster(obj), missing)

            if bound_pairs:
                move_weights(obj, vertex_indices, bound_pairs)

        self.update_table()

    @deco.undo_chunk
    def on_add_unbound_influences(self, *args):
        """スプレッドシートで選択しているインフルエンスを、表示しているオブジェクトのうち持たないものすべてにウェイト 0 で追加する.

        既存のウェイトは変更しない。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        self.add_influences_to_targets([influence for influence in self.get_selected_influences() if cmds.objExists(influence)])

    @deco.undo_chunk
    def on_table_cell_double_clicked(self, row, column):
        """インフルエンス名のセルをダブルクリックしたら、そのインフルエンスのロックを切り替える.

        Args:
            row (int): ダブルクリックしたセルの行
            column (int): ダブルクリックしたセルの列
        """
        item = self.table.item(row, 0)

        if column != 0 or row == 0 or not item or not item.text():

            return

        set_influences_locked([item.text()], not is_influence_locked(item.text()))
        self.update_table()

    @deco.undo_chunk
    def on_lock_selected_influences(self, *args):
        """スプレッドシートで選択しているインフルエンスをロックする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        set_influences_locked(self.get_selected_influences(), True)
        self.update_table()

    @deco.undo_chunk
    def on_lock_unselected_influences(self, *args):
        """表示しているオブジェクトのインフルエンスのうち、スプレッドシートで選択していないものをすべてロックする.

        表に表示していないインフルエンスもロックする。選択しているインフルエンスはロックを解除する。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        targets = self.get_skinned_table_targets()

        if not targets:

            return

        selected_influences = self.get_selected_influences()
        selected_paths = cmds.ls(selected_influences, long=True)
        influences = dict.fromkeys(path for obj, _ in targets for path in _get_bound_paths(obj))
        unselected_influences = [influence for influence in influences if influence not in selected_paths]

        set_influences_locked(unselected_influences, True)
        set_influences_locked(selected_influences, False)
        self.update_table()

    @deco.undo_chunk
    def on_unlock_all_influences(self, *args):
        """シーンのすべての skinCluster のインフルエンスのロックを解除する.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        influences = set()

        for skincluster in cmds.ls(type="skinCluster"):
            influences.update(cmds.ls(cmds.skinCluster(skincluster, q=True, influence=True), long=True))

        set_influences_locked(sorted(influences), False)
        self.update_table()

    def on_select_influences(self, *args):
        """スプレッドシートで選択しているインフルエンスをシーンで選択する.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        influences = [influence for influence in self.get_selected_influences() if cmds.objExists(influence)]

        if not influences:

            return

        cmds.select(influences, replace=True)

    def on_select_influenced_vertices(self, *args):
        """表示しているオブジェクトで、スプレッドシートで選択しているインフルエンスのウェイトを持つ頂点を選択する.

        ウェイトが 0 でなければ微細な値でも対象にする。

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        influences = self.get_selected_influences()

        if not influences:

            return

        self.select_influenced_vertices(influences)

    def select_influenced_vertices(self, influences):
        """表示しているオブジェクトすべてで、インフルエンスのウェイトを持つ頂点を選択する.

        Args:
            influences (list[str]): インフルエンス名

        Returns:
            bool: 選択したら True。該当する頂点が無ければ警告を出して False を返し、選択は変えない
        """
        targets = self.get_skinned_table_targets()

        if not targets:
            cmds.warning("skinCluster を持つメッシュが表示されていません")

            return False

        indices_by_object = {obj: get_influenced_vertices(obj, influences) for obj, _ in targets}

        if not any(indices_by_object.values()):
            cmds.warning("ウェイトを持つ頂点がありません")

            return False

        self.select_vertices(indices_by_object)

        return True

    def select_vertices(self, indices_by_object):
        """メッシュをハイライトして頂点選択モードにし、指定した頂点を置き換え選択する.

        Args:
            indices_by_object (dict[str, list[int]]): メッシュのトランスフォームをキー、選択する頂点のインデックスを値とする辞書。頂点が空のメッシュはハイライトもしない
        """
        objects = [obj for obj, vertex_indices in indices_by_object.items() if vertex_indices]

        # 手動でメッシュを選択してコンポーネントモードに入るのと同じく、オブジェクトモードでメッシュだけを選択してから切り替える
        cmds.selectMode(object=True)
        cmds.select(objects, replace=True)
        cmds.selectMode(component=True)
        cmds.hilite(objects, replace=True)
        cmds.selectType(allComponents=False)
        cmds.selectType(vertex=True)

        # モードの切り替えで復元される頂点選択が残らないよう、切り替え後に解除してから選択する
        cmds.select(clear=True)
        cmds.select(["%s.vtx[%d]" % (obj, v) for obj in objects for v in indices_by_object[obj]], add=True)

    def on_levels_from_table(self, *args):
        """スプレッドシートで選択しているインフルエンスの影響頂点を選択し、そのインフルエンスを選択した状態でレベル補正ダイアログを開く.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        influences = [influence for influence in self.get_selected_influences() if influence not in self.unbound_influences]

        if not influences:

            return

        if self.select_influenced_vertices(influences):
            self.open_levels_dialog(influences)

    @deco.undo_chunk
    def on_zero_unselected_vertices(self, *args):
        """選択頂点が所属するオブジェクトの選択されていない頂点で、スプレッドシートで選択しているインフルエンスのウェイトを 0 にする.

        Args:
            *args: Qt のシグナルから渡される引数。使わない
        """
        influences = self.get_selected_influences()

        if not influences:

            return

        result = zero_weights_on_unselected_vertices(influences)

        if result is None:

            return

        if not result:
            cmds.warning("選択頂点を持つ skinCluster 付きのメッシュに、指定したインフルエンスがありません")

            return

        self.update_table()

    def closeEvent(self, event):
        """ウィンドウを閉じたらウェイトの監視をやめ、開いているダイアログを確定せずに閉じる.

        Args:
            event (QCloseEvent): クローズイベント
        """
        self.weight_monitor.stop()

        # ウィンドウと一緒に破棄されると done を通らず、レベル補正のプレビューが戻らない
        if self.levels_dialog is not None:
            self.levels_dialog.reject()

        if self.curve_dialog is not None:
            self.curve_dialog.reject()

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

    def eventFilter(self, watched, event):
        """スプレッドシートの表示領域の幅が変わったら、2 列目の幅はそのままで 1 列目の幅を増減する.

        表示領域の幅は、ウィンドウの幅のほかに、行数の桁が変わって行番号の幅が変わったときにも変わる。
        1 列目が最小幅になったら 2 列目を縮める。

        Args:
            watched (QObject): イベントの送り先
            event (QEvent): イベント

        Returns:
            bool: イベントを処理済みにするなら True
        """
        if event.type() == QEvent.Resize and watched is self.table.viewport():
            self.set_weight_column_width(self.table.columnWidth(1), event.size().width())

        return super(NN_ToolWindow, self).eventFilter(watched, event)

    def restore_column_widths(self):
        """保存した列幅にする. 保存していなければ 2 列を均等にする.

        ウィンドウの幅を変えても保たれる 2 列目の幅を保存しているので、1 列目は残りの幅にする。
        """
        viewport_width = self.table.viewport().width()
        saved_width = self.settings.value("weight_column_width")
        self.set_weight_column_width(viewport_width - viewport_width // 2 if saved_width is None else int(saved_width), viewport_width)

    def set_weight_column_width(self, weight_column_width, viewport_width):
        """2 列目の幅を設定し、1 列目を残りの幅にする. どちらの列も最小幅より狭くしない. 列幅は保存しない.

        Args:
            weight_column_width (int): 2 列目の幅
            viewport_width (int): スプレッドシートの表示領域の幅
        """
        minimum_width = self.table.horizontalHeader().minimumSectionSize()
        weight_column_width = max(minimum_width, min(weight_column_width, viewport_width - minimum_width))

        self.is_adjusting_columns = True
        self.table.setColumnWidth(0, max(minimum_width, viewport_width - weight_column_width))
        self.table.setColumnWidth(1, weight_column_width)
        self.is_adjusting_columns = False

    def on_column_resized(self, index, old_size, new_size):
        """1 列目の幅を変えたら、2 列の合計がスプレッドシートの幅のままになるよう 2 列目の幅を増減し、列幅を保存する.

        2 列目が最小幅になるところまでしか 1 列目を広げない。

        Args:
            index (int): 幅が変わった列
            old_size (int): 変わる前の幅
            new_size (int): 変わった後の幅
        """
        if index != 0 or self.is_adjusting_columns:

            return

        viewport_width = self.table.viewport().width()
        minimum_width = self.table.horizontalHeader().minimumSectionSize()

        self.is_adjusting_columns = True
        self.table.setColumnWidth(0, min(new_size, viewport_width - minimum_width))
        self.table.setColumnWidth(1, viewport_width - self.table.columnWidth(0))
        self.is_adjusting_columns = False

        self.settings.setValue("weight_column_width", self.table.columnWidth(1))

    def on_copy(self, *args):
        """選択オブジェクトをウェイトの転送元として保存する."""
        self.copied_objects = cmds.ls(selection=True, objectsOnly=True, long=True)

    @deco.undo_chunk
    def on_paste(self, *args):
        """Copy したオブジェクトの先頭から選択オブジェクトへウェイトを転送する.

        コンポーネントを選択していれば、バインド済みのオブジェクトにはその頂点だけに転送する。未バインドならメッシュ全体に転送する。
        ソフト選択が有効なら、バインド済みのオブジェクトにはソフト選択の頂点にも転送し、適用率にソフト選択の影響度を掛ける。
        """
        if not self.copied_objects:
            cmds.warning("Copy されたオブジェクトがありません")

            return

        source = self.copied_objects[0]

        if not cmds.objExists(source):
            cmds.warning("%s が存在しません" % source)

            return

        selections = get_selected_objects_and_vertices()

        if not selections:
            cmds.warning("転送先のオブジェクトを選択してください")

            return

        transfer_weight(source, [obj for obj, _ in selections], dict(selections), self.get_apply_ratio(), get_soft_selection_weights())

    @deco.undo_chunk
    def on_transfer(self, *args):
        """第一選択から他の選択オブジェクトへウェイトを転送する."""
        selections = cmds.ls(selection=True, objectsOnly=True, long=True)

        if len(selections) < 2:
            cmds.warning("転送元と転送先のオブジェクトを選択してください")

            return

        transfer_weight(selections[0], selections[1:], apply_ratio=self.get_apply_ratio())

    def on_apply_ratio_edited(self, text):
        """適用率のエディットボックスを書き換えたら、スライダーを同じ値にする.

        Args:
            text (str): 書き換えた後のエディットボックスの文字列
        """
        try:
            value = float(text)

        except ValueError:

            return

        self.slider_apply_ratio.blockSignals(True)
        self.slider_apply_ratio.setValue(round(min(max(value, 0.0), 1.0) * 100))
        self.slider_apply_ratio.blockSignals(False)

    def on_apply_ratio_slider_changed(self, value):
        """適用率のスライダーを動かしたら、エディットボックスを同じ値にする.

        Args:
            value (int): スライダーの値。適用率の 100 倍
        """
        self.le_apply_ratio.setText("%.2f" % (value / 100.0))

    def get_apply_ratio(self):
        """Paste / Transfer の適用率を取得する.

        Returns:
            float: エディットボックスの値を [0.0, 1.0] に収めたもの。数値でなければスライダーの値
        """
        try:
            value = float(self.le_apply_ratio.text())

        except ValueError:

            return self.slider_apply_ratio.value() / 100.0

        return min(max(value, 0.0), 1.0)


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
