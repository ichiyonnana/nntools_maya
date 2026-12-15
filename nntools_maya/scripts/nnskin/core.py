import itertools
import math
import re
import maya.cmds as cmds
import maya.mel as mel

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

import nnutil.core as nu
import nnutil.ui as ui
import nnutil.decorator as deco
import plugin_util.snapshotState as ss

import nnskin.smooth_weights
import nnskin.relax_deformation

window_name = "NN_Skin"
window = None


def get_window():
    return window


def get_skincluster(target):
    """
    スキンクラスターの取得
    """
    object = nu.get_object(target)
    sc = mel.eval("findRelatedSkinCluster %(object)s" % locals())
    return sc


def conv_to_vtx(target):
    """
    target を頂点に変換する
    オブジェクトの場合
        オブジェクトの持つすべての頂点
    頂点の場合
        そのまま返す
    エッジの場合
        エッジの持つすべての頂点
    フェースの場合
        フェースの持つすべての頂点
    """

    vtx_list = cmds.polyListComponentConversion(target, tv=True)
    vtx_list_flatten = cmds.filterExpand(vtx_list, sm=31)

    return vtx_list_flatten


def get_vtx_weight(vtx):
    """
    指定した頂点のインフルエンスとウェイトの組を辞書で返す
    """
    sc = get_skincluster(nu.get_object(vtx))
    influence_list = cmds.skinCluster(sc, q=True, influence=True)
    weight_list = cmds.skinPercent(sc, vtx, q=True, value=True)
    influence_weight_dic = {}

    for i in range(len(influence_list)):
        influence_weight_dic[influence_list[i]] = weight_list[i]

    return influence_weight_dic


def curve_function(x, mode, formula=None):
    x = min(max(x, 0.0), 1.0)

    if mode == "linear":
        return x

    if mode == "cosine":
        return 0.5 - 0.5 * math.cos(math.pi * x)

    if mode == "formula":
        def f(u):
            variables = {
                "u": u,
                "ui": 1.0-u,
                't': u * math.pi * 2,
                'ti': (1.0-u) * math.pi * 2,
                'sin': math.sin,
                'cos': math.cos,
                'tan': math.tan,
                'pi': math.pi,
                'sqrt': math.sqrt,
                'asin': math.asin,
                'acos': math.acos,
                'atan': math.atan
            }

            return eval(formula, variables)

        y_min = float('inf')
        y_max = float('-inf')

        resolution = 100
        for i in range(0, resolution+1):
            y = f(i / resolution)

            if y < y_min:
                y_min = y

            if y > y_max:
                y_max = y

        return (f(x) - y_min) / (y_max - y_min)

    else:
        raise ValueError(f"不明なモード: {mode}")


def is_reversed_by_influence_axis(vts, start_point, end_point):
    """
    vts がウェイト (0 より大きい) を持つインフルエンスのワールドの X 軸方向の平均で、始点と終点が逆かどうかを判定する
    軸の平均の向きに進む方を終点とする

    Args:
        vts (list[str]): インフルエンスを集める頂点を表すコンポーネント文字列のリスト
        start_point (list[float, float, float]): 始点の座標
        end_point (list[float, float, float]): 終点の座標

    Returns:
        bool: 始点と終点を入れ替えるべきなら True。軸の平均が 0 か、始点と終点を結ぶ直線が軸と垂直で判定できない場合は None
    """
    eps = 1e-6

    influences = set()

    for vtx in vts:
        influences |= {influence for influence, weight in get_vtx_weight(vtx).items() if weight > 0}

    axis = om.MVector()

    for influence in influences:
        matrix = cmds.xform(influence, query=True, matrix=True, worldSpace=True)
        axis += om.MVector(matrix[0:3]).normal()

    direction = om.MPoint(end_point) - om.MPoint(start_point)

    if axis.length() < eps or direction.length() < eps:
        return None

    dot = axis.normal() * direction.normal()

    if abs(dot) < eps:
        return None

    return dot < 0


def _linearize_weight(target, end_vts_weights, end_vts_points, mode="linear", formula=None, use_orig=False):
    """
    指定した代表点のウェイトと座標で指定した対象頂点のウェイトをリニアにする
    vts:
        操作対象頂点
    end_vts_weights:
        複数代表点のインフルエンス-ウェイト辞書をリストでまとめたもの
        [{i1:w1, i2:w2 ...}, {i1:w1, i2:w2 ...}, ...]
    end_vts_points:
        複数代表点の座標をリストでまとめたもの
        [[x,y,z], [x,y,z], ...]
        [0] を始点 (u=0)、[1] を終点 (u=1) とする
    use_orig:
        True なら操作対象頂点の座標を Orig シェイプの同じ頂点 ID の頂点から取る
    """

    # 頂点に変換
    vts = conv_to_vtx(target)
    points = get_points(vts, use_orig=use_orig)

    if points is None:
        return

    # スキンクラスター取得
    sc = get_skincluster(nu.get_object(vts[0]))

    # 各頂点に対して、代表頂点を結ぶ直線上の最も近い点を求め
    # その点の位置で代表頂点のウェイトを内分した値を設定する
    for vtx, point in zip(vts, points):

        # 代表点間の距離
        total_distance = nu.distance(end_vts_points[0], end_vts_points[1])

        # 操作対象の頂点に一番近い直線上の座標を求める
        # この点が代表点間の線分範囲外なら値は近い方の代表点のウェイトで飽和させる (ウェイトの性質上外延はしたくない)
        nearest_point = nu.nearest_point_on_line(end_vts_points[0], end_vts_points[1], point)
        d0 = nu.distance(nearest_point, end_vts_points[0])
        d1 = nu.distance(nearest_point, end_vts_points[1])
        if d0 > total_distance or d1 > total_distance:
            if d0 < d1:
                ratio = 0
            else:
                ratio = 1
        else:
            u = d0 / total_distance
            ratio = curve_function(u, mode=mode, formula=formula)

        # 最終的に頂点に適用するウェイト
        interior_division_weight = {}

        # interior_division_weight に比率をかけたウェイトを合成する
        for influence in end_vts_weights[0].keys():
            if influence not in interior_division_weight:
                interior_division_weight[influence] = 0
            interior_division_weight[influence] = end_vts_weights[0][influence] * (1 - ratio) + end_vts_weights[1][influence] * ratio

        # 頂点に内分したウェイトを適用
        weight_list = [(i, w) for i, w in interior_division_weight.items()]
        cmds.skinPercent(sc, vtx, transformValue=weight_list)


@deco.repeatable
def linearize_weight_with_farthest_points(mode, formula, use_orig=False):
    """
    選択頂点のウェイトを距離でリニアにする
    代表点も選択頂点内から選ぶ
    """

    selections = cmds.ls(selection=True, flatten=True)
    vts = conv_to_vtx(selections)
    points = get_points(vts, use_orig=use_orig)

    if points is None:
        return

    # 最も離れた2点を代表点にする
    end_indices = max(itertools.combinations(range(len(vts)), 2), key=lambda pair: nu.distance(points[pair[0]], points[pair[1]]))

    # Linear と Cosine は始点と終点を入れ替えても結果が同じなので、向きを決めるのは Formula のときだけ
    if mode == "formula":
        is_reversed = is_reversed_by_influence_axis(vts, points[end_indices[0]], points[end_indices[1]])

        if is_reversed is None:
            cmds.warning("インフルエンスの X 軸方向から始点と終点を決められません")

            return

        if is_reversed:
            end_indices = end_indices[::-1]

    # 代表点のウェイトリストと座標リスト
    end_vts_weights = [get_vtx_weight(vts[i]) for i in end_indices]
    end_vts_points = [points[i] for i in end_indices]
    _linearize_weight(vts, end_vts_weights, end_vts_points, mode=mode, formula=formula, use_orig=use_orig)


@deco.repeatable
def linearize_weight_end_to_end(mode, formula=None, use_orig=False):
    """
    選択頂点のウェイトを道のりでリニアにする
    選択頂点もしくは選択エッジをトポロジーで並べ、両端の2頂点を代表点とする
    """
    selections = cmds.ls(selection=True, flatten=True)

    if not selections:
        return

    edges = cmds.filterExpand(selections, sm=32)
    is_edge_selection = bool(edges) and len(edges) == len(selections)

    if is_edge_selection:
        end_vts = nu.get_end_vtx_e(edges)
        vts = conv_to_vtx(edges)
    else:
        vts = conv_to_vtx(selections)
        end_vts = nu.get_end_vtx_v(vts)

    # ループや分岐があると両端が定まらない
    if len(end_vts) != 2:
        cmds.warning("端が 2 つの連続した頂点列もしくはエッジ列を選択してください")
        return

    if is_edge_selection:
        sorted_vts = nu.sortVtx(edges, first_vtx=end_vts[0])
    else:
        sorted_vts = nu.sort_vertices(vts)

    if len(sorted_vts) != len(vts):
        cmds.warning("端が 2 つの連続した頂点列もしくはエッジ列を選択してください")
        return

    points = get_points(sorted_vts, use_orig=use_orig)

    if points is None:
        return

    # Linear と Cosine は始点と終点を入れ替えても結果が同じなので、向きを決めるのは Formula のときだけ
    if mode == "formula":
        is_reversed = is_reversed_by_influence_axis(vts, points[0], points[-1])

        if is_reversed is None:
            cmds.warning("インフルエンスの X 軸方向から始点と終点を決められません")

            return

        if is_reversed:
            sorted_vts.reverse()
            points.reverse()

    # 先頭頂点から各頂点までの道のり
    lengths = [nu.distance(points[i], points[i + 1]) for i in range(len(points) - 1)]
    path_lengths = [0.0] + list(itertools.accumulate(lengths))
    total_length = path_lengths[-1]

    end_vts_weights = [get_vtx_weight(sorted_vts[0]), get_vtx_weight(sorted_vts[-1])]
    sc = get_skincluster(sorted_vts[0])

    for vtx, path_length in zip(sorted_vts, path_lengths):
        ratio = curve_function(path_length / total_length, mode=mode, formula=formula)
        weight_list = [(i, end_vts_weights[0][i] * (1 - ratio) + end_vts_weights[1][i] * ratio) for i in end_vts_weights[0]]
        cmds.skinPercent(sc, vtx, transformValue=weight_list)


# linearize_weight_selected_with_specified_end_points で使用する代表点情報
specified_end_vts_weights = []
specified_end_vts_points = []
# 各代表点の座標を Orig シェイプから取ったかどうか
specified_end_vts_use_origs = []


@deco.repeatable
def set_end_point_with_selection(use_orig=False):
    """
    選択コンポーネントの平均値を代表点に設定する
    """
    selections = cmds.ls(selection=True, flatten=True)
    vts = conv_to_vtx(selections)
    set_end_point_with_vts(vts, use_orig=use_orig)


@deco.repeatable
def set_multi_end_points_with_selection(use_orig=False):
    """
    複数ある選択コンポーネントで複数代表点を設定する
    """
    selections = cmds.ls(selection=True, flatten=True)
    vts = conv_to_vtx(selections)

    for vtx in vts:
        if not set_end_point_with_vts([vtx], use_orig=use_orig):
            break


def get_orig_points(vts):
    """
    頂点と同じ頂点 ID を持つ Orig シェイプの頂点のワールド座標を返す
    ヒストリーがあるとトポロジーが変わっている可能性があり頂点 ID で対応を取れないため、警告して None を返す

    Args:
        vts (list[str]): 頂点を表すコンポーネント文字列のリスト

    Returns:
        list[list[float, float, float]]: vts と同じ順序の座標のリスト。Orig シェイプが無いかヒストリーがある場合は None
    """
    orig_shapes = {}
    points = []

    for vtx in vts:
        shape = nu.get_object(vtx)

        if shape not in orig_shapes:
            if cmds.ls(cmds.listHistory(shape), type="polyBase"):
                cmds.warning(f"ヒストリーがあるため Orig シェイプの頂点を特定できません。ヒストリーを削除してください: {shape}")

                return None

            orig_shape = nu.get_orig_shape(shape)

            if not orig_shape:
                cmds.warning(f"Orig シェイプがありません: {shape}")

                return None

            orig_shapes[shape] = orig_shape

        index = re.search(r"\[(\d+)\]", vtx).group(1)
        points.append(nu.point_from_vertex(f"{orig_shapes[shape]}.vtx[{index}]"))

    return points


def get_points(vts, use_orig=False):
    """
    頂点のワールド座標を返す

    Args:
        vts (list[str]): 頂点を表すコンポーネント文字列のリスト
        use_orig (bool): True なら Orig シェイプの同じ頂点 ID の頂点から座標を取る

    Returns:
        list[list[float, float, float]]: vts と同じ順序の座標のリスト。use_orig が True で Orig の座標を取れない場合は None
    """
    if use_orig:
        return get_orig_points(vts)

    return [nu.point_from_vertex(vtx) for vtx in vts]


@deco.repeatable
def set_end_point_with_vts(vts, use_orig=False):
    """
    選択コンポーネントを代表点にする
    複数ある場合は平均位置の平均ウェイト

    Args:
        vts (list[str]): 代表点にする頂点を表すコンポーネント文字列のリスト
        use_orig (bool): True なら代表点の座標を Orig シェイプの同じ頂点 ID の頂点から取る

    Returns:
        bool: 代表点を設定できたら True
    """

    global specified_end_vts_weights
    global specified_end_vts_points
    global specified_end_vts_use_origs

    points = get_points(vts, use_orig=use_orig)

    if points is None:
        return False

    # 1頂点1辞書でウェイト取得してリストにする
    vts_weight = [get_vtx_weight(vtx) for vtx in vts]

    # 平均化
    avg_vtc_weight = {}
    vts_count = len(vts)

    for vtx_weight in vts_weight:
        for influence, weight in vtx_weight.items():
            if influence not in avg_vtc_weight:
                avg_vtc_weight[influence] = 0
            avg_vtc_weight[influence] += weight / vts_count

    avg_vtc_point = [sum([point[0] for point in points]) / vts_count,
                     sum([point[1] for point in points]) / vts_count,
                     sum([point[2] for point in points]) / vts_count]

    if len(specified_end_vts_weights) < 2:
        specified_end_vts_weights.append(avg_vtc_weight)
        specified_end_vts_points.append(avg_vtc_point)
        specified_end_vts_use_origs.append(use_orig)

    specified_end_vts_weights = [avg_vtc_weight, specified_end_vts_weights[0]]
    specified_end_vts_points = [avg_vtc_point, specified_end_vts_points[0]]
    specified_end_vts_use_origs = [use_orig, specified_end_vts_use_origs[0]]

    return True


@deco.repeatable
def linearize_weight_with_specified_points(mode, formula=None, use_orig=False):
    """
    選択頂点のウェイトを距離でリニアにする
    代表点は事前に指定したものを使用する
    """
    global specified_end_vts_weights
    global specified_end_vts_points
    global specified_end_vts_use_origs

    # 代表点と操作対象頂点の座標が別の空間にならないよう、登録時と Orig の指定が違えば実行しない
    if any(x != use_orig for x in specified_end_vts_use_origs):
        cmds.warning("代表点を登録したときと Orig チェックの状態が違います。登録時の状態に戻すか、代表点を登録し直してください")

        return

    selections = cmds.ls(selection=True, flatten=True)
    vts = conv_to_vtx(selections)

    # 代表点のウェイトリストと座標リスト
    # 登録リストは新しい順なので、先に登録した点が始点になるよう逆順にして渡す
    _linearize_weight(vts, specified_end_vts_weights[::-1], specified_end_vts_points[::-1], mode=mode, formula=formula, use_orig=use_orig)


# ウェイトのコピー元になる代理頂点
proxy_vts = []


@deco.repeatable
def set_proxy_vts(vts):
    proxy_vts = vts


def copy_from_proxy_vts():
    """
    連続する選択頂点内に代理頂点が含まれていれば連続する頂点内をすべて代理頂点のウェイトに設定する
    """
    pass


# コピーしているウェイト情報を持つ辞書
weightclipboard = None


def _get_vertex_ids_by_object(targets):
    """
    コンポーネントやオブジェクトを頂点に変換し、所属するメッシュごとにまとめる

    Args:
        targets (list[str]): コンポーネントもしくはオブジェクトのリスト

    Returns:
        dict[str, list[int]]: メッシュのシェイプのフルパスをキー、昇順の頂点 ID のリストを値とする辞書
    """
    slist = om.MSelectionList()

    for vertices in cmds.polyListComponentConversion(targets, toVertex=True) or []:
        slist.add(vertices)

    ids_by_object = {}

    for i in range(slist.length()):
        dp_obj, comp = slist.getComponent(i)
        ids_by_object.setdefault(dp_obj.fullPathName(), set()).update(om.MFnSingleIndexedComponent(comp).getElements())

    return {obj: sorted(ids) for obj, ids in ids_by_object.items()}


def _get_skin_objects(obj, vertex_ids):
    """
    ウェイトの取得と設定に使う API オブジェクトを取得する

    Args:
        obj (str): メッシュのシェイプのフルパス
        vertex_ids (list[int]): 対象の頂点 ID

    Returns:
        tuple[om.MDagPath, oma.MFnSkinCluster, om.MObject]: (シェイプの DAG パス, skinCluster の関数セット, 頂点のコンポーネント)
    """
    dp_obj = om.MGlobal.getSelectionListByName(obj).getDagPath(0)
    fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(get_skincluster(obj)).getDependNode(0))
    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vertex_ids)

    return dp_obj, fn_skin, vtx_comp


def copy_weight(selections=None):
    """
    選択頂点からウェイトをコピーする
    複数頂点ある場合は平均化して保存する
    """
    global weightclipboard

    if not selections:
        selections = cmds.ls(selection=True)

    if not selections:
        return

    ids_by_object = _get_vertex_ids_by_object(selections)

    # 平均化
    avg_vtc_weight = {}
    vts_count = sum(len(vertex_ids) for vertex_ids in ids_by_object.values())

    for obj, vertex_ids in ids_by_object.items():
        dp_obj, fn_skin, vtx_comp = _get_skin_objects(obj, vertex_ids)
        influences = cmds.skinCluster(fn_skin.name(), q=True, influence=True)

        # ウェイトは頂点ごとに全インフルエンスの分がまとまって並んでいる
        weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)
        weights = list(weights)

        for i, influence in enumerate(influences):
            avg_vtc_weight[influence] = avg_vtc_weight.get(influence, 0) + sum(weights[i::influence_count]) / vts_count

    weightclipboard = avg_vtc_weight


def _paste_weight_to_vertices(dp_obj, fn_skin, vtx_comp, influences, new_weights):
    """
    1 つのメッシュの頂点すべてに同じウェイトを設定する. snapshotState プラグインの undoableSetWeights で Undo できるようにする

    skinPercent の transformValue と同じ結果にする。new_weights のインフルエンスはロックされていても設定する。
    new_weights に無いインフルエンスは、skinCluster の正規化が Interactive なら 0 にし、それ以外なら変えない。
    Interactive でもロックされていれば変えず、残りに収まるよう new_weights を縮める。

    Args:
        dp_obj (om.MDagPath): シェイプの DAG パス
        fn_skin (oma.MFnSkinCluster): skinCluster の関数セット
        vtx_comp (om.MObject): 設定する頂点のコンポーネント
        influences (list[str]): skinCluster の全インフルエンス名
        new_weights (dict[str, float]): インフルエンス名をキー、合計が 1 のウェイトを値とする辞書
    """
    normalize_attr = fn_skin.name() + ".normalizeWeights"
    normalize_mode = cmds.getAttr(normalize_attr)
    is_interactive = normalize_mode == 1

    paste_columns = [(c, new_weights[i]) for c, i in enumerate(influences) if i in new_weights]
    other_columns = [c for c, i in enumerate(influences) if i not in new_weights]

    if is_interactive:
        keep_columns = [c for c in other_columns if cmds.getAttr(influences[c] + ".lockInfluenceWeights")]
    else:
        keep_columns = other_columns

    weights, influence_count = fn_skin.getWeights(dp_obj, vtx_comp)

    for start in range(0, len(weights), influence_count):
        row = [0.0] * influence_count

        for c in keep_columns:
            row[c] = weights[start + c]

        scale = max(0.0, 1.0 - sum(row)) if is_interactive else 1.0

        for c, weight in paste_columns:
            row[c] = weight * scale

        weights[start:start + influence_count] = om.MDoubleArray(row)

    cmds.undoInfo(openChunk=True)

    try:
        # Interactive のままだと、設定時と Undo / Redo 時に Maya が正規化し直して警告を出す
        if normalize_mode != 0:
            cmds.setAttr(normalize_attr, 0)

        ss.set_weights(dp_obj, fn_skin, vtx_comp, om.MIntArray(range(influence_count)), weights)

        if normalize_mode != 0:
            cmds.setAttr(normalize_attr, normalize_mode)

    finally:
        cmds.undoInfo(closeChunk=True)


def paste_weight(selections=None):
    paste_weight_as_possible(selections)


def paste_weight_as_possible(selections=None):
    """
    選択頂点へ保存したウェイトをペーストする
    すでに存在するインフルエンスにのみウェイトをペーストする
    """
    global weightclipboard

    # コピーしているウェイト情報が無ければ終了
    if not weightclipboard:
        return

    # 引数で操作対象が指定されていなければ現在の選択コンポーネントを使用する
    if not selections:
        selections = cmds.ls(selection=True)

    # この時点で操作対象がなければ終了 (引数未指定かつコンポーネント未選択)
    if len(selections) == 0:
        return

    # オブジェクトごとに skinCluster とインフルエンスが異なるのでオブジェクト単位で処理する
    for obj, vertex_ids in _get_vertex_ids_by_object(selections).items():
        dp_obj, fn_skin, vtx_comp = _get_skin_objects(obj, vertex_ids)
        influences = cmds.skinCluster(fn_skin.name(), q=True, influence=True)
        weight_list = [(i, w) for i, w in weightclipboard.items() if i in influences]
        total = sum(w for _, w in weight_list)

        if total <= 0:
            print(f"共通するインフルエンスにウェイトがありません: {obj}")
            continue

        # ペースト先に無いインフルエンスの分はペーストするインフルエンスに比率で配分する
        # 合計が 1 になるのでペースト先にしか無いインフルエンスは 0 になる
        new_weights = {i: w / total for i, w in weight_list}

        _paste_weight_to_vertices(dp_obj, fn_skin, vtx_comp, influences, new_weights)


def paste_weight_force(selections=None):
    """
    選択頂点へ保存したウェイトをペーストする
    別オブジェクトへのペースト等でインフルエンスが足りないときは add influence する
    """
    global weightclipboard

    # コピーしているウェイト情報が無ければ終了
    if not weightclipboard:
        return

    # 引数で操作対象が指定されていなければ現在の選択コンポーネントを使用する
    if not selections:
        selections = cmds.ls(selection=True)

    # この時点で操作対象がなければ終了 (引数未指定かつコンポーネント未選択)
    if len(selections) == 0:
        return

    for obj in _get_vertex_ids_by_object(selections):
        sc = get_skincluster(obj)
        influences = cmds.skinCluster(sc, q=True, influence=True)
        missing = [i for i in weightclipboard if i not in influences]

        if missing:
            cmds.skinCluster(sc, e=True, addInfluence=missing, weight=0)

    paste_weight_as_possible(selections)


def average_weight(selections=None):
    """選択範囲のウェイトを平均化する"""
    global weightclipboard

    tmp = weightclipboard
    copy_weight()
    paste_weight_as_possible()
    weightclipboard = tmp


def get_influence_order(obj):
    skincluster = get_skincluster(obj)

    if skincluster:
        return cmds.skinCluster(skincluster, q=True, influence=True)

    if not skincluster:
        return None


def set_influence_order(obj, influence_order):
    # バインド済みか調べる
    current_skincluster = get_skincluster(obj)
    bound = bool(current_skincluster)

    # APIオブジェクトの初期化
    slist = om.MGlobal.getSelectionListByName(obj)
    dp_obj, comp = slist.getComponent(0)
    fn_mesh = om.MFnMesh(dp_obj)

    if bound:
        # バインド済みならウェイトを保存してアンバインド

        # 現在のウェイトを取得
        dg_skincluster = om.MGlobal.getSelectionListByName(current_skincluster).getDependNode(0)
        fn_skin = oma.MFnSkinCluster(dg_skincluster)

        weights = fn_skin.getWeights(dp_obj, om.MObject.kNullObj)[0]
        influences = cmds.skinCluster(current_skincluster, q=True, influence=True)
        num_influence = len(influences)
        num_vtx = fn_mesh.numVertices
        inf_to_weights = dict()

        # ひとかたまりのウェイトのリストから インフルエンス名:ウェイト の辞書を作成する
        for i, influence in enumerate(influences):
            weights_per_vertex = num_vtx * num_influence
            inf_to_weights[influence] = weights[i::num_influence]

        # バインドポーズに戻す
        bindpose = cmds.listConnections(current_skincluster, source=True, type="dagPose")
        cmds.dagPose(bindpose, restore=True)
        cmds.skinCluster(obj, e=True, unbind=True)

    # 指定の順序でバインド
    print("インフルエンス順の変更: ", obj, influence_order)
    cmds.skinCluster(influence_order, obj, bindMethod=0, toSelectedBones=True, removeUnusedInfluence=False)

    if bound:
        # ウェイトの復帰
        new_skincluster = get_skincluster(obj)
        dg_skincluster = om.MGlobal.getSelectionListByName(new_skincluster).getDependNode(0)
        fn_skin = oma.MFnSkinCluster(dg_skincluster)
        influence_indices = om.MIntArray(list(range(len(fn_skin.influenceObjects()))))
        fn_comp = om.MFnSingleIndexedComponent()
        all_vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
        fn_comp.addElements(list(range(fn_mesh.numVertices)))

        # 保存済みのウェイトを指定のインフルエンス順に並べ直す
        sorted_weights = []
        for vi in range(num_vtx):
            for inf in influence_order:
                if inf in inf_to_weights:
                    sorted_weights.append(inf_to_weights[inf][vi])
                else:
                    sorted_weights.append(0.0)

        # ウェイトの設定
        fn_skin.setWeights(dp_obj, all_vtx_comp, influence_indices, om.MDoubleArray(sorted_weights))


def copy_weights_from_nearest_unselected_vertex(max_distance=1.0):
    """選択頂点に対して一番近い非選択頂点からウェイトをコピーする｡"""
    # 選択を頂点に変換
    selection = cmds.ls(selection=True, flatten=True)
    vtx_list = cmds.polyListComponentConversion(selection, toVertex=True)
    sel_vtx = cmds.filterExpand(vtx_list, sm=31) if vtx_list else []

    if not sel_vtx:
        cmds.warning("頂点を選択してください。")
        return

    mesh = cmds.polyListComponentConversion(sel_vtx[0])[0]
    all_vtx = cmds.ls(mesh + ".vtx[*]", flatten=True)
    sel_set = set(sel_vtx)
    unsel_vtx = [v for v in all_vtx if v not in sel_set]

    def grid_key(pos):
        """座標をグリッドキーに変換して返す"""
        return (int(pos[0] // max_distance), int(pos[1] // max_distance), int(pos[2] // max_distance))

    # 非選択頂点を座標毎に区切って辞書に格納
    grid = {}  # key: (vtx, pos)
    for v in unsel_vtx:
        pos = cmds.pointPosition(v, world=True)
        key = grid_key(pos)
        grid.setdefault(key, []).append((v, pos))

    # スキンクラスターを取得
    sc_list = cmds.ls(cmds.listHistory(mesh), type="skinCluster")

    if not sc_list:
        cmds.warning("スキンクラスターが見つかりません。")
        return
        
    sc = sc_list[0]
    influences = cmds.skinCluster(sc, q=True, inf=True)

    # 選択頂点に対して最も近い非選択頂点からウェイトをコピー
    failed_vtx = []
    max_dist2 = max_distance * max_distance
    for v in sel_vtx:
        # 座標を取得し隣接グリッドから座標を取得
        pos = cmds.pointPosition(v, world=True)
        key = grid_key(pos)
        candidates = []
        for offset_x in [-1, 0, 1]:
            for offset_y in [-1, 0, 1]:
                for offset_z in [-1, 0, 1]:
                    k = (key[0]+offset_x, key[1]+offset_y, key[2]+offset_z)
                    candidates.extend(grid.get(k, []))

        # 隣接グリッドから取得した候補頂点から最も近い頂点を選択
        min_dist2 = None
        nearest = None
        for vtx, coord in candidates:
            dist2 = (pos[0]-coord[0])**2 + (pos[1]-coord[1])**2 + (pos[2]-coord[2])**2
            if min_dist2 is None or dist2 < min_dist2:
                min_dist2 = dist2
                nearest = vtx

        # 指定の距離よりも近い頂点が見つかった場合、ウェイトをコピーする
        # 見つからなかった場合はコピー失敗頂点としてリストに追加する
        if nearest and min_dist2 < max_dist2:
            w = cmds.skinPercent(sc, nearest, q=True, value=True)
            weight_list = list(zip(influences, w))
            cmds.skinPercent(sc, v, transformValue=weight_list)
        else:
            failed_vtx.append(v)

    # コピー失敗頂点を選択し、メッセージを表示
    cmds.warning(f"コピー失敗: {len(failed_vtx)}/{len(sel_vtx)}")

    if failed_vtx:
        cmds.select(failed_vtx, replace=True)

###################################################################################################
###################################################################################################
# UI部


class NN_ToolWindow(object):

    def __init__(self):
        self.window = window_name
        self.title = window_name
        self.size = (10, 10)

        self.ring_source_vertices = []
        self.copied_influence_order = []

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
                ui.header(label="Set")
                cmds.button(l='End (Avg)', width=ui.width(2.5), c=self.on_set_end_point)
                cmds.button(l='End (Multi)', width=ui.width(2.5), c=self.on_set_multi_end_point)
                self.cb_orig = ui.check_box(label="Orig", v=False)

            with ui.row_layout():
                ui.header(label="Linearize")
                cmds.button(l='Specified', width=ui.width(2), c=self.on_linearize_specified)
                cmds.button(l='End to End', c=self.on_linearize_end_to_end)
                cmds.button(l='Farthest', width=ui.width(2), c=self.on_linearize_farthest)

            with ui.row_layout():
                ui.header(label="Mode")
                self.rbc_mode = ui.radio_collection()
                ui.radio_button(label="Linear", width=ui.width(2), select=True)
                ui.radio_button(label="Cosine", width=ui.width(2))
                ui.radio_button(label="Formula", width=ui.width(2.5))

            with ui.row_layout():
                ui.header(label="Formula")
                ui.text(label="f(u) = ", width=ui.width(1.5))
                self.eb_formula = ui.eb_text(text="", width=ui.width(5.5), annotation="u: 代表2点間の位置 [0.0, 1.0]\nui: 1.0 - u\nt: u * 2π\nti: ui * 2π\npi: π\n関数: sin, cos, tan, asin, acos, atan, sqrt")

            with ui.row_layout():
                ui.header(label="Smooth")
                ui.text(label="Targets", width=ui.width(1.5))
                self.eb_smooth_target = ui.eb_text(text="", width=ui.width(5.5))

            with ui.row_layout():
                ui.header(label="")
                self.cb_protect_zero = ui.check_box(label="Protect 0", v=False)
                self.cb_protect_one = ui.check_box(label="Protect 1", v=False)

            with ui.row_layout():
                ui.header(label="")
                ui.text(label="iterate", width=ui.width(1.5))
                self.eb_iterate = ui.eb_int(v=1.0, min=1, max=10, width=ui.width(2))
                ui.text(label="alpha", width=ui.width(1.5))
                self.eb_smooth_blend = ui.eb_float(v=1.0, width=ui.width(2))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Smooth", width=ui.width(3), c=self.on_smooth)
                ui.button(label="Relax Deformation", width=ui.width(4), c=self.on_relax_deformation)

            with ui.row_layout():
                ui.header(label="RingCopy")
                ui.button(label="Set Ring Source", c=self.on_set_ring_source)
                ui.button(label="Ring Paste", c=self.on_ring_paste)

            with ui.row_layout():
                ui.header(label="CopyPaste")
                cmds.button(l='copy', c=self.on_copy)
                cmds.button(l='paste_p', c=self.on_paste_possible)
                cmds.button(l='paste_f', c=self.on_paste_force)
                cmds.button(l='avg', c=self.on_average)

            with ui.row_layout():
                ui.header(label="")
                ui.button(label='copy from nearest', c=self.on_copy_from_nearest)
                self.eb_max_distance = ui.eb_float(v=1.0)

            with ui.row_layout():
                ui.header(label="Inf Order")
                cmds.button(l='copy', c=self.on_copy_influence_order)
                cmds.button(l='paste', c=self.on_paste_influence_order)
                cmds.button(l='compare', c=self.on_compare_influence_order)

            with ui.row_layout():
                ui.header(label="Replace")
                self.eb_replace_before = ui.eb_text(width=ui.width(5))

            with ui.row_layout():
                ui.header(label="")
                self.eb_replace_after = ui.eb_text(width=ui.width(5))
                ui.button(label="Replace", c=self.on_replace)

            with ui.row_layout():
                ui.header(label="Etc")
                cmds.button(l='Checker', c=self.on_skin_checker)
                cmds.button(l='SIWE', c=self.on_siwe)

            with ui.row_layout():
                ui.header()
                cmds.button(l='Delete Dup Orig', c=self.on_delete_unconnected_orig_mesh)
                cmds.button(l='Check Fractions', c=self.on_check_fractions)

    @deco.undo_chunk
    def on_set_end_point(self, *args):
        set_end_point_with_selection(use_orig=ui.get_value(self.cb_orig))

    @deco.undo_chunk
    def on_set_multi_end_point(self, *args):
        set_multi_end_points_with_selection(use_orig=ui.get_value(self.cb_orig))

    @deco.undo_chunk
    def on_set_proxy_point(self, *args):
        selection = cmds.ls(selection=True, flatten=True)
        vts = conv_to_vtx(selection)
        set_proxy_vts(vts)

    @deco.undo_chunk
    def on_linearize_farthest(self, *args):
        linearize_weight_with_farthest_points(mode=self._get_mode(), formula=self.get_formula(), use_orig=ui.get_value(self.cb_orig))

    def _get_mode(self):
        radio_button_name = cmds.radioCollection(self.rbc_mode, q=True, select=True)

        return cmds.radioButton(radio_button_name, q=True, label=True).lower()

    def get_formula(self):
        return ui.get_value(self.eb_formula)

    @deco.undo_chunk
    def on_linearize_specified(self, *args):
        linearize_weight_with_specified_points(mode=self._get_mode(), formula=self.get_formula(), use_orig=ui.get_value(self.cb_orig))

    @deco.undo_chunk
    def on_linearize_end_to_end(self, *args):
        linearize_weight_end_to_end(mode=self._get_mode(), formula=self.get_formula(), use_orig=ui.get_value(self.cb_orig))

    @deco.undo_chunk
    def on_copy_proxy(self, *args):
        copy_from_proxy_vts()

    def on_copy_influence_order(self, *args):
        """選択オブジェクトのインフルエンス順序を保存する"""
        selections = cmds.ls(selection=True, flatten=True)

        if not selections:
            print("バインドされたメッシュを選択してください｡")
            return

        obj = selections[0]
        skincluster = get_skincluster(obj)

        if not skincluster:
            print("バインドされたメッシュを選択してください｡")
            return

        # インフルエンスの順序を保存する
        self.copied_influence_order = get_influence_order(obj)
        print("インフルエンス順をコピー:", self.copied_influence_order)

    def on_paste_influence_order(self, *args):
        """選択オブジェクトのインフルエンス順序をコピーした順序に一致させる"""
        selections = cmds.ls(selection=True, flatten=True)

        if not selections:
            print("オブジェクトを選択してください｡")
            return

        # 全オブジェクトのインフルエンス順序を設定する
        for obj in selections:
            set_influence_order(obj, self.copied_influence_order)

        # 選択の復帰
        cmds.select(selections, replace=True)

    def on_compare_influence_order(self, *args):
        """選択オブジェクトのインフルエンス順序を比較する"""
        selections = cmds.ls(selection=True, flatten=True)

        if not selections:
            print("バインドされたメッシュを選択してください｡")
            return

        for obj in selections:
            dst_skincluster = get_skincluster(obj)
            dst_influence_order = cmds.skinCluster(dst_skincluster, q=True, influence=True)

            if self.copied_influence_order != dst_influence_order:
                print(f"不一致: {obj}")
                print("    ", self.copied_influence_order)
                print("    ", dst_influence_order)
            else:
                print(f"一致: {obj}")

    @deco.undo_chunk
    def on_copy(self, *args):
        copy_weight()

    @deco.undo_chunk
    def on_paste_possible(self, *args):
        paste_weight_as_possible()

    @deco.undo_chunk
    def on_paste_force(self, *args):
        paste_weight_force()

    @deco.undo_chunk
    def on_average(self, *args):
        copy_weight()
        paste_weight_as_possible()

    def on_copy_from_nearest(self, *args):
        max_distance = ui.get_value(self.eb_max_distance)
        if max_distance <= 0:
            max_distance = 0.000001
        copy_weights_from_nearest_unselected_vertex(max_distance=max_distance)

    def on_replace(self, *args):
        # 置換用文字列
        before = ui.get_value(self.eb_replace_before)
        after = ui.get_value(self.eb_replace_after)

        if not before or not after:
            return

        target_vertices = cmds.ls(selection=True, flatten=True)
        if not target_vertices:
            return

        skincluster = get_skincluster(target_vertices[0])

        if not skincluster:
            return

        influences = cmds.skinCluster(skincluster, q=True, influence=True)

        for vtx in target_vertices:
            weights = cmds.skinPercent(skincluster, vtx, q=True, value=True)
            influences_with_weights = [influences[i] for i, weight in enumerate(weights) if weight > 0]

            for before_name in influences_with_weights:
                # 名前の置換
                after_name = re.sub(before, after, before_name)

                if before_name == after_name:
                    continue

                # 置換後の名前が存在すればウェイトを移動する
                if after_name in influences:
                    print(f"move: {before_name} -> {after_name}")
                    cmds.skinPercent(skincluster, vtx, transformMoveWeights=[before_name, after_name])

    def on_delete_unconnected_orig_mesh(self, *args):
        error_objects = []

        for mesh in cmds.ls(type="mesh"):
            if cmds.getAttr(mesh + ".intermediateObject"):
                connections = cmds.listConnections(mesh, destination=True) or []
                non_info_nodes = [c for c in connections if cmds.objectType(c) != "nodeGraphEditorInfo"]
                if not non_info_nodes:
                    error_objects.append(mesh)

        if error_objects:
            print(error_objects)
            cmds.delete(error_objects)

    def on_skin_checker(self, *args):
        import nnskin.check_skin_tool
        nnskin.check_skin_tool.main()

    def on_siwe(self, *args):
        import siweighteditor.siweighteditor
        siweighteditor.siweighteditor.Option()

    def on_check_fractions(self, *args):
        import nnskin.check_weights_fractions
        nnskin.check_weights_fractions.main()

    def on_smooth(self, *args):
        """ウェイトのスムージング"""
        targets = ui.get_value(self.eb_smooth_target).split()
        protect_zero = ui.get_value(self.cb_protect_zero)
        protect_one = ui.get_value(self.cb_protect_one)
        alpha = ui.get_value(self.eb_smooth_blend)
        iterate = ui.get_value(self.eb_iterate)

        for _ in range(iterate):
            nnskin.smooth_weights.smooth_weights(targets, protect_zero=protect_zero, protect_one=protect_one, alpha=alpha)

    @deco.undo_chunk
    def on_relax_deformation(self, *args):
        """現在のポーズの変形形状が滑らかになるようにウェイトを調整する"""
        targets = ui.get_value(self.eb_smooth_target).split()
        alpha = ui.get_value(self.eb_smooth_blend)
        iterate = ui.get_value(self.eb_iterate)

        for _ in range(iterate):
            nnskin.relax_deformation.relax_deformation_weights(targets, alpha=alpha)

    def on_set_ring_source(self, *args):
        """Ring Paste のソースとなる頂点を保存する"""
        selection = cmds.ls(selection=True, flatten=True)
        if not selection:
            print("Select vertices to set as ring source")
            return

        self.ring_source_vertices = conv_to_vtx(selection)
        print(f"Vertices as ring source: {self.ring_source_vertices}")

    def on_ring_paste(self, *args):
        """選択したエッジ列の中にソースとなる頂点が含まれていればその頂点のウェイトをエッジ列にペーストする"""
        # 選択エッジを連続するエッジ列ごとに分割
        selection = cmds.ls(selection=True, flatten=True)
        if not selection:
            print("Select vertices to paste ring")
            return

        edges = cmds.filterExpand(selection, sm=32)
        if not edges:
            print("Select edges to paste ring")
            return

        polylines = nu.get_all_polylines(edges)

        # エッジ列ごとにペースト処理
        for edges in polylines:
            target_vertices = [x for x in conv_to_vtx(edges) if x not in self.ring_source_vertices]
            print("target vertices: ", target_vertices)

            source_vertices = [x for x in conv_to_vtx(edges) if x in self.ring_source_vertices]
            if not source_vertices:
                print("No source vertices in selection")
                continue

            # ソースからターゲットへウェイトをコピー
            cmds.select(source_vertices)
            copy_weight()
            cmds.select(target_vertices)
            paste_weight()


def showNNToolWindow():
    NN_ToolWindow().create()


def main():
    showNNToolWindow()


if __name__ == "__main__":
    main()
