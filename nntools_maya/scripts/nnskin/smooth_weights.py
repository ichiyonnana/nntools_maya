
"指定インフルエンスのウェイトスムース"
import re

import maya.cmds as cmds
import maya.mel as mel
import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

import plugin_util.snapshotState as ss


def smooth_weights(targets, protect_zero=False, protect_one=False, alpha=1.0):
    """選択頂点の指定インフルエンスのウェイトを隣接頂点のウェイトで平滑化する

    指定インフルエンスのウェイトを隣接頂点のウェイトのエッジ長の逆数による加重平均に置き換え､
    対象インフルエンスの合計の変化分を対象外のインフルエンスに現在のウェイトの比率で割り振る｡

    Args:
        targets (list[str]): スムースするインフルエンス名のリスト｡ 空ならすべてのインフルエンス
        protect_zero (bool, optional): True で現在 0 の対象インフルエンスのウェイトを 0 のまま維持する. Defaults to False.
        protect_one (bool, optional): True でいずれかのインフルエンスのウェイトが 1 の頂点を変更しない. Defaults to False.
        alpha (float, optional): 現在のウェイトとスムース後のウェイトのブレンド率｡ 0 で変化なし､ 1 で完全にスムース. Defaults to 1.0.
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
        smooth_object_weights(obj, sorted(set(vids)), targets, protect_zero, protect_one, alpha)


def smooth_object_weights(obj, vids, targets, protect_zero, protect_one, alpha):
    """1 オブジェクトの指定頂点の指定インフルエンスのウェイトを平滑化する

    Args:
        obj (str): 対象のメッシュオブジェクト名
        vids (list[int]): 対象の頂点 ID のリスト
        targets (list[str]): スムースするインフルエンス名のリスト｡ 空ならすべてのインフルエンス
        protect_zero (bool):True で現在 0 の対象インフルエンスのウェイトを 0 のまま維持する
        protect_one (bool): True でいずれかのインフルエンスのウェイトが 1 の頂点を変更しない
        alpha (float): 現在のウェイトとスムース後のウェイトのブレンド率
    """
    skin_cluster = mel.eval(f"findRelatedSkinCluster {obj}")

    if not skin_cluster:
        return

    dag = om.MGlobal.getSelectionListByName(obj).getDagPath(0)
    fn_mesh = om.MFnMesh(dag)
    fn_skin = oma.MFnSkinCluster(om.MGlobal.getSelectionListByName(skin_cluster).getDependNode(0))

    influences = fn_skin.influenceObjects()
    num_influences = len(influences)
    influence_names = [inf.partialPathName().split("|")[-1] for inf in influences]

    if targets:
        target_indices = [ii for ii, name in enumerate(influence_names) if name in targets]
    else:
        target_indices = list(range(num_influences))

    other_indices = [ii for ii in range(num_influences) if ii not in target_indices]

    if not target_indices:
        cmds.warning(f"{obj}: no influences match smooth targets")
        return

    positions = fn_mesh.getPoints()
    vitr = om.MItMeshVertex(dag)

    # メッシュ全体ではなく対象頂点と隣接頂点のウェイトだけを読むため、先に隣接頂点を集める
    neighbors_by_vid = {}
    for vid in vids:
        vitr.setIndex(vid)
        neighbors_by_vid[vid] = vitr.getConnectedVertices()

    read_vids = sorted(set(vids).union(*neighbors_by_vid.values()))
    position_by_vid = {vid: i for i, vid in enumerate(read_vids)}
    fn_read_comp = om.MFnSingleIndexedComponent()
    read_comp = fn_read_comp.create(om.MFn.kMeshVertComponent)
    fn_read_comp.addElements(read_vids)

    # ウェイトのリスト｡ 頂点で全インフルエンスのウェイトがまとまっている [v1w1, v1w2, v1w3, v2w1, v2w2, v2w3] の形
    # 頂点は read_vids の順に並んでいるので、頂点 ID から位置を引くには position_by_vid を使う
    current_weights = fn_skin.getWeights(dag, read_comp)[0]
    new_weights = om.MDoubleArray(current_weights)

    for vid in vids:
        base = num_influences * position_by_vid[vid]
        current = current_weights[base:base + num_influences]

        if protect_one and any([w >= 0.9999 for w in current]):
            continue

        # 対象インフルエンスごとに隣接頂点のウェイトをエッジ長の逆数で加重平均する
        smoothed = [0.0] * len(target_indices)
        total_distance_weight = 0.0
        for neighbor_vid in neighbors_by_vid[vid]:
            length = (positions[vid] - positions[neighbor_vid]).length()

            if length <= 0.0:
                continue

            distance_weight = 1.0 / length
            neighbor_base = num_influences * position_by_vid[neighbor_vid]
            for k, ii in enumerate(target_indices):
                smoothed[k] += current_weights[neighbor_base + ii] * distance_weight

            total_distance_weight += distance_weight

        if total_distance_weight <= 0.0:
            continue

        smoothed = [w / total_distance_weight for w in smoothed]

        if protect_zero:
            smoothed = [w if current[ii] > 0.0 else 0.0 for w, ii in zip(smoothed, target_indices)]

        new_targets = [(1.0 - alpha) * current[ii] + alpha * w for w, ii in zip(smoothed, target_indices)]

        # 対象インフルエンスの合計の変化分を対象外のインフルエンスに現在の比率で割り振る
        vertex_total = sum(current)
        other_total = sum([current[ii] for ii in other_indices])
        new_target_total = sum(new_targets)

        if other_total > 0.0 and new_target_total <= vertex_total:
            target_scale = 1.0
            other_scale = (vertex_total - new_target_total) / other_total

        elif new_target_total > 0.0:
            # 割り振り先が無いか足りない場合は対象インフルエンスだけで頂点の合計を保つ
            target_scale = vertex_total / new_target_total
            other_scale = 0.0

        else:
            continue

        for w, ii in zip(new_targets, target_indices):
            new_weights[base + ii] = w * target_scale

        for ii in other_indices:
            new_weights[base + ii] = current[ii] * other_scale

    # ウェイトの設定
    all_influences = om.MIntArray(list(range(num_influences)))
    fn_comp = om.MFnSingleIndexedComponent()
    vtx_comp = fn_comp.create(om.MFn.kMeshVertComponent)
    fn_comp.addElements(vids)
    weights = []
    for vid in vids:
        base = num_influences * position_by_vid[vid]
        weights.extend(new_weights[base:base + num_influences])
    da_weights = om.MDoubleArray(weights)

    ss.set_weights(dag, fn_skin, vtx_comp, all_influences, da_weights)
