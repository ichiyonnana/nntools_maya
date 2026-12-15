
"現在のポーズの変形形状が滑らかになるようにウェイトを調整する"
import re

import maya.cmds as cmds
import maya.mel as mel
import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

import plugin_util.snapshotState as ss

# ウェイト変化量に対する正則化の強さ｡ 頂点周りの平均エッジ長の 2 乗に掛けて使う
REGULARIZATION = 0.1

# 現在のウェイトで計算した変形位置と実際の変形位置のずれの許容量 (平均エッジ長に対する比)
VERIFY_TOLERANCE = 0.001


def relax_deformation_weights(targets, alpha=1.0):
    """選択頂点のウェイトを現在のポーズの変形形状が滑らかになるように調整する

    変形後の形状からバインドポーズ由来の凹凸を除いた分だけをラプラシアンで均した位置を目標とし､
    頂点ごとにその目標に最も近づくウェイトを最小二乗で求める｡
    対象は現在 0 より大きいウェイトを持つインフルエンスのみで､ 頂点のウェイトの合計は変えない｡
    対象外のインフルエンスは現在の比率を保ったまま 1 つのインフルエンスとして扱い､ 合計の変化を現在の比率で割り振る｡

    Args:
        targets (list[str]): 調整するインフルエンス名のリスト｡ 空ならすべてのインフルエンス
        alpha (float, optional): 現在のウェイトと求めたウェイトのブレンド率｡ 0 で変化なし､ 1 で求めたウェイトそのもの. Defaults to 1.0.
    """
    selections = cmds.ls(selection=True, flatten=True)

    if not selections:
        return

    vertices = cmds.filterExpand(cmds.polyListComponentConversion(selections, toVertex=True), selectionMask=31) or []

    # 頂点をオブジェクト毎に分類
    object_vids = dict()
    for vtx in vertices:
        obj, compstr = vtx.split(".")
        vid = int(re.search(r"\d+", compstr).group(0))
        object_vids.setdefault(obj, []).append(vid)

    for obj, vids in object_vids.items():
        relax_object_weights(obj, sorted(set(vids)), targets, alpha)


def get_matrix_plug_value(plug):
    """matrix 型のプラグの値を取得する

    Args:
        plug (om.MPlug): matrix 型のプラグ

    Returns:
        om.MMatrix: プラグの値
    """

    return om.MFnMatrixData(plug.asMObject()).matrix()


def get_influence_matrices(fn_skin, influences):
    """インフルエンスごとに入力形状のローカル座標から出力形状のローカル座標への変換行列を求める

    skinCluster のリニアスキンは 出力 = Σ w_j * (入力 * geomMatrix * bindPreMatrix_j * matrix_j) * geomMatrix^-1 なので､
    その括弧内と geomMatrix^-1 をまとめた行列を返す｡

    Args:
        fn_skin (oma.MFnSkinCluster): skinCluster の関数セット
        influences (om.MDagPathArray): influenceObjects() で取得したインフルエンス

    Returns:
        list[om.MMatrix]: influenceObjects() の順に並べた変換行列
    """
    geom_matrix = get_matrix_plug_value(fn_skin.findPlug("geomMatrix", False))
    geom_matrix_inverse = geom_matrix.inverse()
    bind_pre_plug = fn_skin.findPlug("bindPreMatrix", False)
    matrix_plug = fn_skin.findPlug("matrix", False)

    matrices = []
    for influence in influences:
        logical_index = fn_skin.indexForInfluenceObject(influence)
        bind_pre_matrix = get_matrix_plug_value(bind_pre_plug.elementByLogicalIndex(logical_index))
        influence_matrix = get_matrix_plug_value(matrix_plug.elementByLogicalIndex(logical_index))
        matrices.append(geom_matrix * bind_pre_matrix * influence_matrix * geom_matrix_inverse)

    return matrices


def solve_linear(a, b):
    """連立一次方程式 a x = b を部分ピボット選択付きのガウスの消去法で解く

    Args:
        a (list[list[float]]): n x n の係数行列
        b (list[float]): 長さ n の右辺

    Returns:
        list[float] or None: 解｡ 係数行列が特異なら None
    """
    n = len(b)
    m = [list(row) + [b[i]] for i, row in enumerate(a)]

    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))

        if abs(m[pivot][col]) < 1e-12:
            return None

        m[col], m[pivot] = m[pivot], m[col]

        for r in range(col + 1, n):
            factor = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= factor * m[col][c]

    x = [0.0] * n
    for r in reversed(range(n)):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]

    return x


def solve_weight_delta(q, residual, reg, fixed):
    """ウェイトの変化量 d を ||Σ d_j q_j - residual||² + reg * ||d||² が最小かつ Σ d = 0 となるように求める

    fixed に含まれるインフルエンスの変化量は指定値に固定し､ 残りのインフルエンスだけを解く｡

    Args:
        q (list[om.MVector]): インフルエンスごとの､ そのインフルエンスに 100% 追従したときの位置
        residual (om.MVector): 目標位置と現在の変形位置の差
        reg (float): 正則化の強さ
        fixed (dict[int, float]): 変化量を固定するインフルエンスの q 内の番号と固定値

    Returns:
        list[float] or None: q の順に並べたウェイトの変化量｡ 解けなければ None
    """
    free = [j for j in range(len(q)) if j not in fixed]

    if not free:
        return None

    # 固定分を差し引いた残差と､ 自由な変化量の合計が満たすべき値
    target = om.MVector(residual)
    for j, d in fixed.items():
        target -= q[j] * d

    free_sum = -sum(fixed.values())

    # Σ d = free_sum の制約付き最小化をラグランジュ乗数を加えた連立方程式で解く
    n = len(free)
    a = [[0.0] * (n + 1) for _ in range(n + 1)]
    b = [0.0] * (n + 1)
    for r, jr in enumerate(free):
        for c, jc in enumerate(free):
            a[r][c] = q[jr] * q[jc]

        a[r][r] += reg
        a[r][n] = 1.0
        a[n][r] = 1.0
        b[r] = q[jr] * target

    b[n] = free_sum

    solution = solve_linear(a, b)

    if solution is None:
        return None

    delta = [0.0] * len(q)
    for j, d in fixed.items():
        delta[j] = d

    for r, j in enumerate(free):
        delta[j] = solution[r]

    return delta


def relax_object_weights(obj, vids, targets, alpha):
    """1 オブジェクトの指定頂点のウェイトを現在のポーズの変形形状が滑らかになるように調整する

    Args:
        obj (str): 対象のメッシュオブジェクト名
        vids (list[int]): 対象の頂点 ID のリスト
        targets (list[str]): 調整するインフルエンス名のリスト｡ 空ならすべてのインフルエンス
        alpha (float): 現在のウェイトと求めたウェイトのブレンド率
    """
    skin_cluster = mel.eval(f"findRelatedSkinCluster {obj}")

    if not skin_cluster:
        return

    dag = om.MGlobal.getSelectionListByName(obj).getDagPath(0)
    dag.extendToShape()
    fn_mesh = om.MFnMesh(dag)
    fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(skin_cluster).getDependNode(0))

    influences = fn_skin.influenceObjects()
    num_influences = len(influences)
    influence_names = [inf.partialPathName().split("|")[-1] for inf in influences]

    if targets:
        target_indices = {ii for ii, name in enumerate(influence_names) if name in targets}
    else:
        target_indices = set(range(num_influences))

    if not target_indices:
        cmds.warning(f"{obj}: no influences match relax targets")
        return

    matrices = get_influence_matrices(fn_skin, influences)

    deformed_points = fn_mesh.getPoints()
    geometry_index = fn_skin.indexForOutputShape(dag.node())
    input_plug = fn_skin.findPlug("input", False).elementByLogicalIndex(geometry_index).child(fn_skin.attribute("inputGeometry"))
    input_points = om.MFnMesh(input_plug.asMObject()).getPoints()

    vitr = om.MItMeshVertex(dag)
    neighbors_by_vid = {}
    for vid in vids:
        vitr.setIndex(vid)
        neighbors_by_vid[vid] = vitr.getConnectedVertices()

    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vids)

    # ウェイトのリスト｡ 頂点で全インフルエンスのウェイトがまとまっている [v1w1, v1w2, v1w3, v2w1, v2w2, v2w3] の形
    current_weights = fn_skin.getWeights(dag, vtx_comp)[0]
    new_weights = om.MDoubleArray(current_weights)

    mismatch_count = 0

    for i, vid in enumerate(vids):
        neighbors = neighbors_by_vid[vid]

        if not neighbors:
            continue

        base = num_influences * i
        current = current_weights[base:base + num_influences]
        active = [j for j in range(num_influences) if current[j] > 0.0]
        active_targets = [j for j in active if j in target_indices]
        active_others = [j for j in active if j not in target_indices]

        if not active_targets:
            continue

        input_point = input_points[vid]
        deformed_point = om.MVector(deformed_points[vid])
        q_by_influence = {j: om.MVector(input_point * matrices[j]) for j in active}

        # 現在のウェイトでの変形位置
        current_point = om.MVector()
        for j in active:
            current_point += q_by_influence[j] * current[j]

        # 対象外のインフルエンスは現在の比率を保ったまま 1 つのインフルエンスとして扱い､ 最後の要素に置く
        q = [q_by_influence[j] for j in active_targets]
        w0 = [current[j] for j in active_targets]
        other_total = sum(current[j] for j in active_others)
        if active_others:
            other_point = om.MVector()
            for j in active_others:
                other_point += q_by_influence[j] * current[j]

            q.append(other_point / other_total)
            w0.append(other_total)

        if len(q) < 2:
            continue

        edge_length = sum((deformed_points[n] - deformed_points[vid]).length() for n in neighbors) / len(neighbors)

        # skinCluster 以外の変形が加わっているなどで計算が合わない頂点は変更しない
        if (current_point - deformed_point).length() > edge_length * VERIFY_TOLERANCE:
            mismatch_count += 1
            continue

        # 変形後とバインドポーズそれぞれのラプラシアン (隣接頂点の平均との差)
        deformed_laplacian = om.MVector()
        input_laplacian = om.MVector()
        for n in neighbors:
            deformed_laplacian += om.MVector(deformed_points[n] - deformed_points[vid])
            input_laplacian += om.MVector(input_points[n] - input_points[vid])

        deformed_laplacian /= len(neighbors)
        input_laplacian /= len(neighbors)

        # バインドポーズにもともとある凹凸を現在の変形で移したものを差し引き､ 変形で生じた凹凸だけを均す
        blended_matrix = om.MMatrix([[0.0] * 4] * 4)
        for j, wj in zip(active, w0):
            blended_matrix += matrices[j] * wj

        residual = deformed_laplacian - input_laplacian * blended_matrix

        reg = REGULARIZATION * edge_length * edge_length

        # 負になったウェイトを 0 に固定して解き直す
        fixed = {}
        delta = None
        while True:
            delta = solve_weight_delta(q, residual, reg, fixed)

            if delta is None:
                break

            negatives = [k for k in range(len(q)) if k not in fixed and w0[k] + delta[k] < 0.0]

            if not negatives:
                break

            for k in negatives:
                fixed[k] = -w0[k]

        if delta is None:
            continue

        for k, j in enumerate(active_targets):
            new_weights[base + j] = max(0.0, w0[k] + alpha * delta[k])

        # 対象外のインフルエンスの合計の変化を現在の比率で割り振る
        if active_others:
            other_scale = max(0.0, other_total + alpha * delta[-1]) / other_total
            for j in active_others:
                new_weights[base + j] = current[j] * other_scale

    if mismatch_count:
        cmds.warning(f"{obj}: {mismatch_count} vertices skipped because the deformed position does not match linear skinning")

    # 合計は保っているので､ Interactive のまま書き込んで誤差の修正による警告が出ないよう書き込みの間だけ正規化を止める
    normalize_weights = cmds.getAttr(f"{skin_cluster}.normalizeWeights")
    cmds.setAttr(f"{skin_cluster}.normalizeWeights", 0)

    try:
        all_influences = om.MIntArray(list(range(num_influences)))
        ss.set_weights(dag, fn_skin, vtx_comp, all_influences, new_weights)

    finally:
        cmds.setAttr(f"{skin_cluster}.normalizeWeights", normalize_weights)
