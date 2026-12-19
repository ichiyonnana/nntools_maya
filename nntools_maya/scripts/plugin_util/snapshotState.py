"""プラグインを作成せずに API 経由でのデータ編集を Undo/Redo するためのモジュール。

snapshotStatePlugin.py のユーティリティモジュール｡コマンドを呼び出す関数とプラグインをロードする関数｡
API による Undo 不可能な編集の前後で snapshot() を呼び、必要な情報を保存する。
"""
import os
import maya.cmds as cmds

# undo/redo 用のプラグインロード
plugin_name = "snapshotStatePlugin.py"
cmds.loadPlugin(plugin_name)


class SnapshotStateWith(object):
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def __enter__(self):
        cmds.snapshotState(*self.args, **self.kwargs)
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        cmds.snapshotState(*self.args, **self.kwargs)


def snapshot_state(*args, **kwargs):
    """指定したオブジェクトの法線や頂点座標を保存する。Undo/Redo 時は復元を行う。

    Args:
        targets (lsit[str]): 情報を保存するオブジェクトの名前
        normal (bool, option): True で法線を保存する
        position (bool, option): True で頂点座標を保存する
        color (bool, option): True で頂点カラーを保存する
        smooth (bool, option): True でソフトエッジ/ハードエッジを保存する
        weight (bool, option): True でウェイトを保存する
    """
    return SnapshotStateWith(*args, **kwargs)


# undoableSetWeights に渡すデータ。大量のウェイトをコマンドの引数で渡すと遅いのでモジュールに置く
pending_set_weights = None


def set_weights(dp_obj, fn_skin, vtx_comp, influence_indices, weights):
    """指定した頂点のウェイトを正規化せずに設定する。Undo/Redo 時はその頂点の分だけを書き戻す。

    snapshot_state と違ってメッシュ全体のウェイトを保存しないので、メッシュが大きくても遅くならない。

    Args:
        dp_obj (om.MDagPath): メッシュのシェイプの DAG パス
        fn_skin (oma.MFnSkinCluster): skinCluster の関数セット
        vtx_comp (om.MObject): 設定する頂点のコンポーネント
        influence_indices (om.MIntArray): インフルエンスの influenceObjects() での並び順の番号。weights の列の順
        weights (om.MDoubleArray): 頂点ごとに influence_indices の順で並べたウェイト
    """
    global pending_set_weights

    pending_set_weights = (dp_obj, fn_skin, vtx_comp, influence_indices, weights)

    try:
        cmds.undoableSetWeights()

    finally:
        pending_set_weights = None


# undoableSetFaceVertexNormals に渡すデータ
pending_set_face_vertex_normals = None


def set_face_vertex_normals(dp_obj, normals, face_ids, vertex_ids):
    """指定した頂点フェースの法線を設定する。Redo 時は同じ値を設定し直す。

    Undo では値を戻さないので、先に cmds.polyNormalPerVertex でヒストリノードを作り、その Undo でノードごと取り消されるようにしておく。

    Args:
        dp_obj (om.MDagPath): メッシュのシェイプの DAG パス
        normals (list[om.MVector]): 設定するオブジェクト空間の法線
        face_ids (list[int]): normals の各要素に対応するフェースの ID
        vertex_ids (list[int]): normals の各要素に対応する頂点の ID
    """
    global pending_set_face_vertex_normals

    pending_set_face_vertex_normals = (dp_obj, normals, face_ids, vertex_ids)

    try:
        cmds.undoableSetFaceVertexNormals()

    finally:
        pending_set_face_vertex_normals = None
