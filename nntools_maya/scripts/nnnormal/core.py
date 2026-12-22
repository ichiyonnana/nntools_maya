"""モデルの法線を調整するツール."""
import contextlib
import functools
import math

import maya.cmds as cmds
import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

import nnutil.core as nu
import nnutil.ui as ui
import plugin_util.snapshotState as ss

window_name = "NN_Normal"

# Offset のモード
MODE_ADD = "add"
MODE_MUL = "mul"
MODE_ROT = "rot"

# 計算に使う空間
SPACE_WORLD = "world"
SPACE_OBJECT = "object"

AXES = ("x", "y", "z")

# モードごとの数値ボタンの値
OFFSET_STEPS = {
    MODE_ADD: (-0.5, -0.1, 0.1, 0.5),
    MODE_MUL: (0.5, 0.9, 1.1, 1.5),
    MODE_ROT: (-5.0, -1.0, 1.0, 5.0),
}

# モードごとのエディットボックスの範囲。Mul は制限なしの代わりに十分大きな値にする
OFFSET_RANGES = {
    MODE_ADD: (-1.0, 1.0),
    MODE_MUL: (-1000000.0, 1000000.0),
    MODE_ROT: (-180.0, 180.0),
}

# 設定を保存する optionVar の名前と初期値
option_mode = ("NN_Normal_mode", MODE_ADD)
option_offsets = {(mode, axis): ("NN_Normal_%s_%s" % (mode, axis), 1.0 if mode == MODE_MUL else 0.0) for mode in OFFSET_STEPS for axis in AXES}
option_smooth_rate = ("NN_Normal_smoothRate", 0.25)
option_average_rate = ("NN_Normal_averageRate", 0.25)
option_neutral_rate = ("NN_Normal_neutralRate", 0.25)
option_distance_weighted = ("NN_Normal_distanceWeighted", True)
option_keep_border = ("NN_Normal_keepBorder", False)
option_space = ("NN_Normal_space", SPACE_WORLD)

# これより短いベクトルは向きが定まらないとみなす
ZERO_LENGTH = 1e-6

# 法線が変わったとみなす差の大きさ
NORMAL_TOLERANCE = 1e-4


def load_option(option):
    """optionVar から設定を読み込む.

    Args:
        option (tuple[str, str|float|bool]): optionVar の名前と、保存されていないときの初期値

    Returns:
        str|float|bool: 設定値。初期値と同じ型で返す
    """
    name, default = option

    if not cmds.optionVar(exists=name):
        return default

    return type(default)(cmds.optionVar(q=name))


def save_option(option, value):
    """設定を optionVar に保存する.

    Args:
        option (tuple[str, str|float|bool]): optionVar の名前と初期値
        value (str|float|bool): 保存する値
    """
    name, default = option

    if isinstance(default, str):
        cmds.optionVar(stringValue=(name, value))

    elif isinstance(default, bool):
        cmds.optionVar(intValue=(name, int(value)))

    else:
        cmds.optionVar(floatValue=(name, value))


class Target(object):
    """1 つのメッシュの中で操作対象になる範囲.

    Attributes:
        shape (str): メッシュシェイプのフルパス
        is_object (bool): オブジェクトとして選択されているか
        face_vertices (set[tuple[int, int]]): 対象の頂点フェース。(フェース ID, 頂点 ID)
        vertices (set[int]): 頂点単位で対象になった頂点の ID。オブジェクト・頂点・エッジ選択が該当する
    """

    def __init__(self, shape):
        """コンストラクタ.

        Args:
            shape (str): メッシュシェイプのフルパス
        """
        self.shape = shape
        self.is_object = False
        self.face_vertices = set()
        self.vertices = set()


class MeshData(object):
    """計算に使うメッシュの形状と法線. 位置と法線は space の空間で持つ.

    スキンメッシュではスキンで変形する前の状態を持つ。fix_normal で設定した法線はスキンの前段に入るため。

    Attributes:
        shape (str): メッシュシェイプのフルパス
        space (str): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT
        matrix (om.MMatrix): オブジェクト空間から計算に使う空間への変換行列
        points (list[om.MPoint]): 頂点の位置
        faces (list[list[int]]): フェースごとの頂点 ID
        normals (dict[tuple[int, int], om.MVector]): 頂点フェースごとの法線
        locks (dict[tuple[int, int], bool]): 頂点フェースごとのロック状態
        smooths (list[bool]): エッジごとのソフトエッジかどうか
        edges (list[tuple[int, int]]): エッジごとの両端の頂点 ID
        edge_faces (list[list[int]]): エッジごとの接するフェース ID
        vertex_faces (list[list[int]]): 頂点ごとの所属するフェース ID
        vertex_edges (list[list[int]]): 頂点ごとのつながっているエッジ ID
    """

    def __init__(self, shape, before_skin=True, space=SPACE_WORLD):
        """コンストラクタ.

        Args:
            shape (str): メッシュシェイプのフルパス
            before_skin (bool, optional): スキンメッシュのとき、スキンで変形する前の状態を読むか. Defaults to True.
            space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
        """
        self.shape = shape
        self.space = space

        dp_shape = get_dag_path(shape)
        self.matrix = dp_shape.inclusiveMatrix() if space == SPACE_WORLD else om.MMatrix()

        # メッシュデータは MObject の参照が無くなると失効するので、読み終わるまで変数に持つ
        data = get_skin_input(shape) if before_skin else None
        fn_mesh = om.MFnMesh(data if data else dp_shape)

        self.points = [p * self.matrix for p in fn_mesh.getPoints(om.MSpace.kObject)]
        self.faces = [list(fn_mesh.getPolygonVertices(fi)) for fi in range(fn_mesh.numPolygons)]
        self.smooths = [fn_mesh.isEdgeSmooth(ei) for ei in range(fn_mesh.numEdges)]
        self.edges = [tuple(fn_mesh.getEdgeVertices(ei)) for ei in range(fn_mesh.numEdges)]

        normals = [om.MVector(n).transformAsNormal(self.matrix).normal() for n in fn_mesh.getNormals()]
        locks = [bool(fn_mesh.isNormalLocked(ni)) for ni in range(len(normals))]
        normal_ids = iter(fn_mesh.getNormalIds()[1])

        self.normals = {}
        self.locks = {}
        self.vertex_faces = [[] for _ in self.points]

        for fi, vertices in enumerate(self.faces):
            for vi in vertices:
                ni = next(normal_ids)
                self.normals[(fi, vi)] = normals[ni]
                self.locks[(fi, vi)] = locks[ni]
                self.vertex_faces[vi].append(fi)

        edge_ids = {}
        self.vertex_edges = [[] for _ in self.points]

        for ei, vertices in enumerate(self.edges):
            edge_ids[frozenset(vertices)] = ei

            for vi in vertices:
                self.vertex_edges[vi].append(ei)

        self.edge_faces = [[] for _ in self.edges]

        for fi, vertices in enumerate(self.faces):
            for i, vi in enumerate(vertices):
                ei = edge_ids[frozenset((vertices[i - 1], vi))]
                self.edge_faces[ei].append(fi)

    def get_face_normal(self, face_id):
        """フェースの法線を取得する.

        Args:
            face_id (int): フェース ID

        Returns:
            om.MVector: 正規化された法線。面積が無いフェースはゼロベクトル
        """
        points = [om.MVector(self.points[vi]) for vi in self.faces[face_id]]
        normal = om.MVector()

        for i, point in enumerate(points):
            normal += (points[i - 1] - points[0]) ^ (point - points[0])

        # 反転スケールでは頂点の並びから求めた向きが逆になる
        if self.matrix.det4x4() < 0:
            normal = -normal

        return normal.normal()


def get_dag_path(name):
    """ノード名から MDagPath を取得する.

    Args:
        name (str): ノード名

    Returns:
        om.MDagPath: DAG パス
    """
    return om.MGlobal.getSelectionListByName(name).getDagPath(0)


def get_deformers(shape, node_type):
    """シェイプを変形しているデフォーマーのうち、指定した種類のものを取得する.

    ヒストリには転送元メッシュなど他のシェイプのデフォーマーも含まれるので、出力先がシェイプのものだけにする。

    Args:
        shape (str): メッシュシェイプのフルパス
        node_type (str): ノードの種類

    Returns:
        list[str]: デフォーマーのノード名。シェイプに近い順
    """
    nodes = cmds.ls(cmds.listHistory(shape), type=node_type)

    return [node for node in nodes if any(cmds.ls(geometry, long=True) == [shape] for geometry in cmds.deformer(node, q=True, geometry=True) or [])]


def get_skin_input(shape):
    """スキンで変形する前のメッシュデータを取得する.

    Args:
        shape (str): メッシュシェイプのフルパス

    Returns:
        om.MObject or None: メッシュデータ。スキンメッシュでなければ None
    """
    skin_clusters = get_deformers(shape, "skinCluster")

    if not skin_clusters:
        return None

    mo_skin = om.MGlobal.getSelectionListByName(skin_clusters[-1]).getDependNode(0)
    fn_skin = oma.MFnSkinCluster(mo_skin)
    index = fn_skin.indexForOutputShape(get_dag_path(shape).node())
    plug = fn_skin.findPlug("input", False).elementByLogicalIndex(index)

    return plug.child(fn_skin.attribute("inputGeometry")).asMObject()


@contextlib.contextmanager
def disable_skin(shape):
    """スキンによる変形を一時的に止め、シェイプをバインド時の形状にする. with で使う.

    Args:
        shape (str): メッシュシェイプのフルパス
    """
    envelopes = {node + ".envelope": cmds.getAttr(node + ".envelope") for node in get_deformers(shape, "skinCluster")}

    try:
        for attribute in envelopes:
            cmds.setAttr(attribute, 0)

        yield

    finally:
        for attribute, value in envelopes.items():
            cmds.setAttr(attribute, value)


def bake_history(shape):
    """デフォーマー以外のヒストリを焼き込む.

    Args:
        shape (str): メッシュシェイプのフルパス
    """
    cmds.bakePartialHistory(shape, prePostDeformers=True)


def set_edge_smoothness(shape, edge_ids, smooth):
    """エッジのソフト / ハードを設定する.

    Args:
        shape (str): メッシュシェイプのフルパス
        edge_ids (list[int]): エッジ ID
        smooth (bool): True でソフト、False でハード
    """
    cmds.polySoftEdge(["%s.e[%d]" % (shape, ei) for ei in edge_ids], angle=180 if smooth else 0, constructionHistory=True)


def restore_smooths(shape, smooths):
    """エッジのソフト / ハードを、指定した状態と違うものだけ設定し直す.

    Args:
        shape (str): メッシュシェイプのフルパス
        smooths (list[bool]): エッジごとのソフトエッジかどうか
    """
    current_smooths = nu.get_smooths(shape)

    for smooth in (True, False):
        edge_ids = [ei for ei, value in enumerate(smooths) if value == smooth and current_smooths[ei] != smooth]

        if edge_ids:
            set_edge_smoothness(shape, edge_ids, smooth)


def fix_normal(shape, normals, face_ids, vertex_ids):
    """頂点フェース法線を設定し、再評価で元に戻らないように固定する.

    Args:
        shape (str): 対象のメッシュシェイプ
        normals (list[MVector]): 設定するオブジェクト空間の法線
        face_ids (list[int]): normals の各要素に対応するフェースの ID
        vertex_ids (list[int]): normals の各要素に対応する頂点の ID
    """
    dp_shape = get_dag_path(shape)
    smooths = nu.get_smooths(shape)

    # API で書き換えた法線は Undo で戻らないので、書き込み先の polyNormalPerVertex ノードを cmds で作り、その Undo で取り消されるようにする
    # ヒストリの無いメッシュではノードが作られないので、状態を変えない polySoftEdge で先にヒストリを作る
    set_edge_smoothness(shape, [0], smooths[0])
    cmds.polyNormalPerVertex("%s.vtxFace[%d][%d]" % (shape, vertex_ids[0], face_ids[0]), normalXYZ=tuple(normals[0]))

    ss.set_face_vertex_normals(dp_shape, normals, face_ids, vertex_ids)

    # 同じ頂点の法線が揃うと Maya がハードエッジをソフトに変えるので、元に戻す
    restore_smooths(shape, smooths)

    # 設定した法線は skinCluster の後段の polyNormalPerVertex に入り、そのままではポーズに追従しない
    # ベイクで Orig シェイプに移して追従させる
    bake_history(shape)


def set_mesh_normals(mesh, normals):
    """mesh の空間の法線を設定して固定する.

    Args:
        mesh (MeshData): 対象のメッシュ
        normals (dict[tuple[int, int], om.MVector]): 頂点フェースごとの mesh の空間の法線
    """
    if not normals:
        return

    inverse_matrix = mesh.matrix.inverse()
    keys = list(normals)
    local_normals = [normals[key].transformAsNormal(inverse_matrix).normal() for key in keys]
    fix_normal(mesh.shape, local_normals, [fi for fi, vi in keys], [vi for fi, vi in keys])


def get_changed_normals(mesh, current_mesh, ignored=()):
    """編集前から向きが変わった頂点フェースの、編集前の法線を取得する.

    Args:
        mesh (MeshData): 編集前のメッシュ
        current_mesh (MeshData): 現在のメッシュ
        ignored (Container[tuple[int, int]], optional): 調べない頂点フェース. Defaults to ().

    Returns:
        dict[tuple[int, int], om.MVector]: 頂点フェースごとの編集前の法線
    """
    return {key: normal for key, normal in mesh.normals.items() if key not in ignored and (normal - current_mesh.normals[key]).length() > NORMAL_TOLERANCE}


def get_mesh_shapes(node):
    """ノードが表すメッシュシェイプを取得する.

    Args:
        node (str): DAG ノード

    Returns:
        list[str]: メッシュシェイプのフルパス。トランスフォームがメッシュを持たなければ子孫のすべてのメッシュ
    """
    if cmds.objectType(node, isAType="shape"):
        return cmds.ls(node, long=True, noIntermediate=True, type="mesh")

    shapes = cmds.listRelatives(node, shapes=True, noIntermediate=True, type="mesh", fullPath=True)

    if not shapes:
        shapes = cmds.listRelatives(node, allDescendents=True, noIntermediate=True, type="mesh", fullPath=True)

    return shapes or []


def add_component(target, component):
    """選択コンポーネントを頂点フェースに変換して対象に加える.

    Args:
        target (Target): 加える先
        component (om.MObject): 頂点・エッジ・フェース・頂点フェース・UV のコンポーネント
    """
    fn_mesh = om.MFnMesh(get_dag_path(target.shape))
    api_type = component.apiType()

    if api_type == om.MFn.kMeshVtxFaceComponent:
        target.face_vertices.update((fi, vi) for vi, fi in om.MFnDoubleIndexedComponent(component).getElements())

        return

    counts = {
        om.MFn.kMeshVertComponent: fn_mesh.numVertices,
        om.MFn.kMeshEdgeComponent: fn_mesh.numEdges,
        om.MFn.kMeshPolygonComponent: fn_mesh.numPolygons,
        om.MFn.kMeshMapComponent: fn_mesh.numUVs(fn_mesh.currentUVSetName()),
    }

    if api_type not in counts:
        return

    fn_component = om.MFnSingleIndexedComponent(component)
    ids = set(range(counts[api_type]) if fn_component.isComplete else fn_component.getElements())

    if api_type == om.MFn.kMeshEdgeComponent:
        target.vertices.update(vi for ei in ids for vi in fn_mesh.getEdgeVertices(ei))

    elif api_type == om.MFn.kMeshVertComponent:
        target.vertices.update(ids)

    elif api_type == om.MFn.kMeshPolygonComponent:
        target.face_vertices.update((fi, vi) for fi in ids for vi in fn_mesh.getPolygonVertices(fi))

    else:
        uv_counts, uv_ids = fn_mesh.getAssignedUVs(fn_mesh.currentUVSetName())
        uv_ids = iter(uv_ids)

        for fi, count in enumerate(uv_counts):
            # UV が割り当てられていないフェースは count が 0
            if count:
                target.face_vertices.update([(fi, vi) for vi in fn_mesh.getPolygonVertices(fi) if next(uv_ids) in ids])


def get_targets():
    """現在の選択から操作対象を取得する.

    Returns:
        list[Target]: メッシュごとの操作対象
    """
    selection = om.MGlobal.getActiveSelectionList()
    targets = {}

    def get_target(shape):
        """シェイプの Target を取得する. 同じシェイプは 1 つにまとめる.

        Args:
            shape (str): メッシュシェイプのフルパス

        Returns:
            Target: シェイプの操作対象
        """
        uuid = om.MFnDependencyNode(get_dag_path(shape).node()).uuid().asString()

        return targets.setdefault(uuid, Target(shape))

    for i in range(selection.length()):
        try:
            dag_path, component = selection.getComponent(i)

        except (TypeError, RuntimeError):
            # DAG ノードではない
            continue

        shapes = get_mesh_shapes(dag_path.fullPathName())

        if component.isNull():
            for shape in shapes:
                get_target(shape).is_object = True

        elif shapes:
            add_component(get_target(shapes[0]), component)

    for target in targets.values():
        fn_mesh = om.MFnMesh(get_dag_path(target.shape))

        if target.is_object:
            target.vertices = set(range(fn_mesh.numVertices))

        if target.vertices:
            for fi in range(fn_mesh.numPolygons):
                target.face_vertices.update((fi, vi) for vi in fn_mesh.getPolygonVertices(fi) if vi in target.vertices)

    return [target for target in targets.values() if target.face_vertices]


def get_border_edges(mesh, face_vertices):
    """対象と対象外の頂点フェースを分けるエッジのうち、ソフトエッジのものを取得する.

    Args:
        mesh (MeshData): 調べるメッシュ
        face_vertices (set[tuple[int, int]]): 対象の頂点フェース

    Returns:
        list[int]: エッジ ID
    """
    border_edges = []

    for ei, vertices in enumerate(mesh.edges):
        if not mesh.smooths[ei]:
            continue

        if any(len({(fi, vi) in face_vertices for fi in mesh.edge_faces[ei]}) == 2 for vi in vertices):
            border_edges.append(ei)

    return border_edges


def prepare_edit(space=SPACE_WORLD, excluded_shape=None):
    """選択から操作対象を取得し、法線を計算できる状態にする. 対象の境界にはハードエッジを入れる.

    Args:
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
        excluded_shape (str, optional): 選択されていても対象にしないメッシュシェイプのフルパス. Defaults to None.

    Returns:
        list[tuple[MeshData, Target]]: メッシュと操作対象。法線は境界をハードエッジにする前の値
    """
    items = []
    targets = [target for target in get_targets() if target.shape != excluded_shape]

    if not targets:
        cmds.warning("メッシュかコンポーネントを選択してください")

    for target in targets:
        if get_deformers(target.shape, "transferAttributes"):
            cmds.warning("TransferAttributes があるため編集できません。先に CleanUp を実行してください: %s" % target.shape)
            continue

        bake_history(target.shape)
        mesh = MeshData(target.shape, space=space)
        border_edges = get_border_edges(mesh, target.face_vertices)

        if border_edges:
            set_edge_smoothness(target.shape, border_edges, False)
            bake_history(target.shape)

            for ei in border_edges:
                mesh.smooths[ei] = False

        items.append((mesh, target))

    return items


def finish_edit(mesh, normals, ignored=()):
    """計算した法線を設定する. それ以外の法線は、編集の影響で向きが変わっていれば元の向きで固定する.

    Args:
        mesh (MeshData): 編集前のメッシュ
        normals (dict[tuple[int, int], om.MVector]): 設定する mesh の空間の法線
        ignored (Container[tuple[int, int]], optional): 向きが変わっても戻さない頂点フェース. Defaults to ().
    """
    new_normals = get_changed_normals(mesh, MeshData(mesh.shape, space=mesh.space), ignored)
    new_normals.update(normals)

    if not new_normals:
        return

    set_mesh_normals(mesh, new_normals)

    # 法線を固定したことで、未ロックの法線が再計算されて変わることがある
    set_mesh_normals(mesh, get_changed_normals(mesh, MeshData(mesh.shape, space=mesh.space), set(ignored) | set(new_normals)))


def undoable_edit(function):
    """編集を 1 回の Undo にまとめ、終了時に選択を復元するデコレーター.

    Args:
        function (Callable): 編集を行う関数

    Returns:
        Callable: デコレートされた関数
    """
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        """チャンクを開いて関数を実行する."""
        cmds.undoInfo(openChunk=True, chunkName=function.__name__)
        selection = cmds.ls(selection=True, long=True)

        try:
            function(*args, **kwargs)

        finally:
            if selection:
                cmds.select(selection, replace=True)

            else:
                cmds.select(clear=True)

            cmds.undoInfo(closeChunk=True)

    return wrapper


def blend_normal(current, goal, rate):
    """現在の法線に目標の法線をブレンドする.

    Args:
        current (om.MVector): 現在の法線
        goal (om.MVector): 目標の法線
        rate (float): ブレンド率。1.0 で goal になる

    Returns:
        om.MVector or None: 正規化された法線。向きが定まらなければ None
    """
    normal = current * (1.0 - rate) + goal * rate

    return normal.normal() if normal.length() > ZERO_LENGTH else None


def sum_vectors(vectors):
    """ベクトルを合計する.

    Args:
        vectors (Iterable[om.MVector]): 合計するベクトル

    Returns:
        om.MVector: 合計
    """
    return sum(vectors, om.MVector())


def get_pools(items):
    """平均を求める単位に分ける. オブジェクト選択はオブジェクトごと、コンポーネント選択は全体で 1 つにする.

    オブジェクト空間はオブジェクトごとに異なるので、コンポーネント選択でもオブジェクトごとにする。

    Args:
        items (list[tuple[MeshData, Target]]): メッシュと操作対象

    Returns:
        list[list[tuple[MeshData, Target]]]: 単位ごとの操作対象
    """
    pools = [[item] for item in items if item[1].is_object or item[0].space == SPACE_OBJECT]
    components = [item for item in items if not item[1].is_object and item[0].space == SPACE_WORLD]

    return pools + ([components] if components else [])


def get_average_normal(items):
    """対象の法線の平均を取得する. 頂点ごとに平均してから全頂点を同じ重みで平均する.

    Args:
        items (list[tuple[MeshData, Target]]): メッシュと操作対象

    Returns:
        om.MVector or None: 正規化された平均法線。向きが定まらなければ None
    """
    vertex_normals = []

    for mesh, target in items:
        sums = {}

        for fi, vi in target.face_vertices:
            sums[vi] = sums.get(vi, om.MVector()) + mesh.normals[(fi, vi)]

        vertex_normals += [normal.normal() for normal in sums.values() if normal.length() > ZERO_LENGTH]

    if not vertex_normals:
        return None

    average = sum_vectors(vertex_normals) / len(vertex_normals)

    return average.normal() if average.length() > ZERO_LENGTH else None


@undoable_edit
def offset_normal(mode, axis, value, space=SPACE_WORLD):
    """選択範囲の法線の 1 成分に加算・乗算するか、1 軸まわりに回転する.

    Args:
        mode (str): MODE_ADD / MODE_MUL / MODE_ROT
        axis (str): "x" / "y" / "z"
        value (float): 加算値、倍率、または回転角度 (度)
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    index = AXES.index(axis)
    rotation = om.MQuaternion(math.radians(value), om.MVector([1.0 if i == index else 0.0 for i in range(3)]))

    for mesh, target in prepare_edit(space):
        normals = {}

        for key in target.face_vertices:
            normal = om.MVector(mesh.normals[key])

            if mode == MODE_ROT:
                normal = normal.rotateBy(rotation)

            else:
                component = normal[index] + value if mode == MODE_ADD else normal[index] * value
                normal[index] = max(-1.0, min(1.0, component))

            if normal.length() > ZERO_LENGTH:
                normals[key] = normal.normal()

        finish_edit(mesh, normals)


@undoable_edit
def spherize_normal(rate, space=SPACE_WORLD):
    """選択範囲の法線を、中心から放射状に広がる向きへブレンドする.

    Args:
        rate (float): ブレンド率。1.0 で放射方向になる
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    for pool in get_pools(prepare_edit(space)):
        points = [om.MVector(mesh.points[vi]) for mesh, target in pool for vi in {vi for fi, vi in target.face_vertices}]
        center = sum_vectors(points) / len(points)

        for mesh, target in pool:
            normals = {}

            for key in target.face_vertices:
                direction = om.MVector(mesh.points[key[1]]) - center

                if direction.length() <= ZERO_LENGTH:
                    continue

                normal = blend_normal(mesh.normals[key], direction.normal(), rate)

                if normal is not None:
                    normals[key] = normal

            finish_edit(mesh, normals)


def split_by_hard_edges(mesh, vertex_id):
    """頂点に所属するフェースを、ハードエッジで区切られたまとまりに分ける.

    Args:
        mesh (MeshData): メッシュ
        vertex_id (int): 頂点 ID

    Returns:
        list[set[int]]: まとまりごとのフェース ID
    """
    groups = [{fi} for fi in mesh.vertex_faces[vertex_id]]

    for ei in mesh.vertex_edges[vertex_id]:
        if mesh.smooths[ei]:
            connected = [group for group in groups if not group.isdisjoint(mesh.edge_faces[ei])]
            groups = [group for group in groups if group not in connected] + [set().union(*connected)]

    return groups


def get_adjacent_normal(mesh, vertex_id, face_ids, distance_weighted):
    """隣接頂点の平均法線を取得する.

    Args:
        mesh (MeshData): メッシュ
        vertex_id (int): 中心の頂点 ID
        face_ids (set[int]): 参照するフェース。これらに接するエッジの先の頂点だけを、そのフェース側の法線で参照する
        distance_weighted (bool): エッジが短いほど重くするか

    Returns:
        om.MVector or None: 正規化された平均法線。向きが定まらなければ None
    """
    total = om.MVector()

    for ei in mesh.vertex_edges[vertex_id]:
        faces = [fi for fi in mesh.edge_faces[ei] if fi in face_ids]

        if not faces:
            continue

        v1, v2 = mesh.edges[ei]
        adjacent = v2 if v1 == vertex_id else v1
        normal = sum_vectors(mesh.normals[(fi, adjacent)] for fi in faces)

        if normal.length() <= ZERO_LENGTH:
            continue

        weight = 1.0

        if distance_weighted:
            length = mesh.points[vertex_id].distanceTo(mesh.points[adjacent])

            if length <= ZERO_LENGTH:
                continue

            weight = 1.0 / length

        total += normal.normal() * weight

    return total.normal() if total.length() > ZERO_LENGTH else None


@undoable_edit
def smooth_normal(rate, distance_weighted=True, detached=False, keep_border=False, space=SPACE_WORLD):
    """選択範囲の法線に、隣接頂点の平均法線をブレンドする.

    頂点単位で選択された頂点は、ハードエッジを無視して頂点内の法線を統一する。
    フェース・頂点フェース・UV 選択の範囲は、ハードエッジで区切られたまとまりごとに処理する。

    Args:
        rate (float): ブレンド率。1.0 で隣接頂点の平均になる
        distance_weighted (bool, optional): エッジが短いほど重くするか. Defaults to True.
        detached (bool, optional): 頂点単位で選択された頂点も、ハードエッジで区切られたまとまりごとに処理するか. Defaults to False.
        keep_border (bool, optional): ポリゴンボーダーにつながる頂点を変更しないか. まとまりごとに処理する頂点では、選択範囲の境界に入れたものも含むハードエッジにつながる頂点も変更しない. Defaults to False.
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    for mesh, target in prepare_edit(space):
        normals = {}

        for vi in {vi for fi, vi in target.face_vertices}:
            if vi in target.vertices and not detached:
                if keep_border and any(len(mesh.edge_faces[ei]) == 1 for ei in mesh.vertex_edges[vi]):
                    continue

                groups = [set(mesh.vertex_faces[vi])]

            elif keep_border and any(not mesh.smooths[ei] or len(mesh.edge_faces[ei]) == 1 for ei in mesh.vertex_edges[vi]):
                continue

            else:
                groups = [group for group in split_by_hard_edges(mesh, vi) if all((fi, vi) in target.face_vertices for fi in group)]

            for group in groups:
                adjacent_normal = get_adjacent_normal(mesh, vi, group, distance_weighted)

                if adjacent_normal is None:
                    continue

                current_normal = sum_vectors(mesh.normals[(fi, vi)] for fi in group).normal()
                normal = blend_normal(current_normal, adjacent_normal, rate)

                if normal is not None:
                    normals.update({(fi, vi): normal for fi in group})

        finish_edit(mesh, normals)


@undoable_edit
def average_normal(rate, space=SPACE_WORLD):
    """選択範囲の法線に、選択範囲全体の平均法線をブレンドする.

    Args:
        rate (float): ブレンド率。1.0 ですべて同じ法線になる
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    for pool in get_pools(prepare_edit(space)):
        average = get_average_normal(pool)

        if average is None:
            cmds.warning("法線の平均がゼロになるため変更しません: %s" % ", ".join(mesh.shape for mesh, target in pool))

        for mesh, target in pool:
            normals = {}

            if average is not None:
                blended = {key: blend_normal(mesh.normals[key], average, rate) for key in target.face_vertices}
                normals = {key: normal for key, normal in blended.items() if normal is not None}

            finish_edit(mesh, normals)


@undoable_edit
def reverse_normal():
    """選択範囲の法線を反転する. フェースの表裏は変えない."""
    for mesh, target in prepare_edit():
        finish_edit(mesh, {key: -mesh.normals[key] for key in target.face_vertices})


@undoable_edit
def reset_normal(space=SPACE_WORLD):
    """選択範囲の法線を、所属するフェースの法線の重み付けのない平均にする. ハードエッジは無視し、属性は残す.

    Args:
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    for mesh, target in prepare_edit(space):
        sums = {}

        for fi, vi in target.face_vertices:
            sums[vi] = sums.get(vi, om.MVector()) + mesh.get_face_normal(fi)

        finish_edit(mesh, {(fi, vi): sums[vi].normal() for fi, vi in target.face_vertices if sums[vi].length() > ZERO_LENGTH})


@undoable_edit
def neutral_normal(rate, space=SPACE_WORLD):
    """選択範囲の法線に、Reset と同じ向きをブレンドする.

    Args:
        rate (float): ブレンド率。1.0 で Reset と同じ向きになる
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    for mesh, target in prepare_edit(space):
        sums = {}

        for fi, vi in target.face_vertices:
            sums[vi] = sums.get(vi, om.MVector()) + mesh.get_face_normal(fi)

        normals = {}

        for fi, vi in target.face_vertices:
            if sums[vi].length() <= ZERO_LENGTH:
                continue

            normal = blend_normal(mesh.normals[(fi, vi)], sums[vi].normal(), rate)

            if normal is not None:
                normals[(fi, vi)] = normal

        finish_edit(mesh, normals)


@undoable_edit
def unlock_normal():
    """選択範囲の法線のロックを解除する."""
    for mesh, target in prepare_edit():
        cmds.polyNormalPerVertex(["%s.vtxFace[%d][%d]" % (mesh.shape, vi, fi) for fi, vi in target.face_vertices], unFreezeNormal=True)

        # ロックを解除すると Maya がハードエッジをソフトに変えることがあるので、元に戻す
        restore_smooths(mesh.shape, mesh.smooths)
        bake_history(mesh.shape)
        finish_edit(mesh, {}, ignored=target.face_vertices)


@undoable_edit
def paste_normal(normal, space=SPACE_WORLD):
    """選択範囲の法線をすべて同じ向きにする.

    Args:
        normal (om.MVector): 設定する法線
        space (str, optional): normal の空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    for mesh, target in prepare_edit(space):
        finish_edit(mesh, {key: normal.normal() for key in target.face_vertices})


def copy_normal(space=SPACE_WORLD):
    """選択範囲の平均法線を取得する. メッシュは変更しない.

    Args:
        space (str, optional): 計算に使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.

    Returns:
        om.MVector or None: space の空間の平均法線。取得できなければ None
    """
    items = []

    # スキンの一時停止を Undo に残さない
    undo_state = cmds.undoInfo(q=True, state=True)
    cmds.undoInfo(stateWithoutFlush=False)

    try:
        for target in get_targets():
            with disable_skin(target.shape):
                items.append((MeshData(target.shape, before_skin=False, space=space), target))

    finally:
        cmds.undoInfo(stateWithoutFlush=undo_state)

    if not items:
        cmds.warning("メッシュかコンポーネントを選択してください")

        return None

    average = get_average_normal(items)

    if average is None:
        cmds.warning("法線の平均がゼロになるためコピーしません")

    return average


def get_selected_object():
    """選択されている最初のオブジェクトを取得する.

    Returns:
        str or None: メッシュを持つトランスフォームのフルパス。グループなら DAG 順で最初のもの。オブジェクトが選択されていなければ None
    """
    selection = om.MGlobal.getActiveSelectionList()

    for i in range(selection.length()):
        try:
            dag_path, component = selection.getComponent(i)

        except (TypeError, RuntimeError):
            # DAG ノードではない
            continue

        shapes = get_mesh_shapes(dag_path.fullPathName()) if component.isNull() else []

        if shapes:
            return cmds.listRelatives(shapes[0], parent=True, fullPath=True)[0]

    return None


@undoable_edit
def transfer_normal(source, space=SPACE_WORLD):
    """選択範囲の法線に、ソースの法線を TransferAttributes で転送する. 転送ノードは残さない.

    Args:
        source (str): ソースのトランスフォームのフルパス
        space (str, optional): 位置の対応と法線の向きに使う空間。SPACE_WORLD / SPACE_OBJECT. Defaults to SPACE_WORLD.
    """
    source_shape = get_mesh_shapes(source)[0]

    # TransferAttributes は sampleSpace に関わらず、ソースのオブジェクト空間の法線をそのまま書き込む
    source_matrix = get_dag_path(source_shape).inclusiveMatrix() if space == SPACE_WORLD else om.MMatrix()
    sample_space = 0 if space == SPACE_WORLD else 1

    for mesh, target in prepare_edit(space, excluded_shape=source_shape):
        with disable_skin(source_shape), disable_skin(mesh.shape):
            nodes = cmds.transferAttributes(source_shape, mesh.shape, transferPositions=0, transferNormals=1, transferUVs=0, transferColors=0, sampleSpace=sample_space, searchMethod=3, flipUVs=0, colorBorders=1)
            transferred = MeshData(mesh.shape, before_skin=False, space=SPACE_OBJECT)
            cmds.delete(nodes)

        restore_smooths(mesh.shape, mesh.smooths)
        bake_history(mesh.shape)
        finish_edit(mesh, {key: transferred.normals[key].transformAsNormal(source_matrix).normal() for key in target.face_vertices})


def confirm_delete_transfer(nodes):
    """法線以外も転送している TransferAttributes があれば、削除してよいか確認する.

    Args:
        nodes (list[str]): 削除する TransferAttributes ノード

    Returns:
        bool: 削除してよければ True
    """
    labels = (("transferPositions", "頂点の位置"), ("transferUVs", "UV"), ("transferColors", "頂点カラー"))
    messages = []

    for node in nodes:
        transferred = ["・" + label for attribute, label in labels if cmds.getAttr(node + "." + attribute)]

        if transferred:
            messages.append("\n".join(["%s は法線以外も転送しています。" % node] + transferred))

    if not messages:
        return True

    proceed = "法線だけ適用して削除"
    cancel = "キャンセル"
    message = "\n\n".join(messages + ["それでも削除しますか？"])
    result = cmds.confirmDialog(title="CleanUp", message=message, button=[proceed, cancel], defaultButton=cancel, cancelButton=cancel, dismissString=cancel)

    return result == proceed


def cleanup_shape(shape):
    """メッシュのデフォーマー以外のヒストリと TransferAttributes を削除し、削除前の法線を再設定する.

    Args:
        shape (str): メッシュシェイプのフルパス
    """
    # 法線はスキンの前段に設定するので、バインド時の形状での見た目を削除前の法線とする
    with disable_skin(shape):
        mesh = MeshData(shape, before_skin=False)
        transfer_nodes = get_deformers(shape, "transferAttributes")

        if transfer_nodes:
            cmds.delete(transfer_nodes)

        bake_history(shape)
        restore_smooths(shape, mesh.smooths)
        bake_history(shape)

        current_mesh = MeshData(shape)
        finish_edit(mesh, {key: mesh.normals[key] for key, locked in mesh.locks.items() if locked and not current_mesh.locks[key]})


@undoable_edit
def cleanup_normal():
    """選択オブジェクトのデフォーマー以外のヒストリと TransferAttributes を、法線の見た目を保って削除する."""
    shapes = [target.shape for target in get_targets()]

    if not shapes:
        cmds.warning("メッシュかコンポーネントを選択してください")

    shapes = [shape for shape in shapes if confirm_delete_transfer(get_deformers(shape, "transferAttributes"))]

    for shape in shapes:
        cleanup_shape(shape)


class NN_ToolWindow(object):
    """法線を調整するツールのウィンドウ."""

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

        self.mode = load_option(option_mode)
        self.space = load_option(option_space)

        # Copy した法線と、そのときのエディットボックスの値
        self.copied_normal = None
        self.copied_values = None

        # Copy したオブジェクト。リネームや親の変更があっても追えるようにノードで持つ
        self.copied_object = None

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
                ui.header(label="Space")
                ui.radio_collection()

                for space, label in ((SPACE_WORLD, "World"), (SPACE_OBJECT, "Object")):
                    ui.radio_button(label=label, width=ui.width(2.5), height=ui.height(1), select=space == self.space, onCommand=functools.partial(self.on_change_space, space))

            ui.separator(width=ui.width(10), height=2)

            with ui.row_layout():
                ui.header(label="Offset")
                ui.radio_collection()

                for mode, label in ((MODE_ADD, "Add"), (MODE_MUL, "Mul"), (MODE_ROT, "Rot")):
                    ui.radio_button(label=label, width=ui.width(2.5), height=ui.height(1), select=mode == self.mode, onCommand=functools.partial(self.on_change_mode, mode))

            self.offset_fields = {}
            self.offset_buttons = {}

            for axis in AXES:
                with ui.row_layout():
                    on_change = functools.partial(self.on_change_offset, axis)

                    ui.header(label="")
                    ui.button(label=axis.upper(), c=functools.partial(self.on_offset_field, axis))
                    self.offset_fields[axis] = ui.eb_float(step=0.001, width=ui.width(1.75), cc=on_change, dc=on_change)
                    self.offset_buttons[axis] = [ui.button(label="", width=ui.width(1.25), c=functools.partial(self.on_offset_step, axis, index)) for index in range(4)]

            self.update_offset_ui()

            ui.separator(width=ui.width(10), height=ui.height(0.5))

            with ui.row_layout():
                ui.header(label="Spherize")

                for percent in (1, 10, 25, 50, 100):
                    ui.button(label="%d%%" % percent, c=functools.partial(self.on_spherize, percent / 100.0), width=ui.width(1.5))

            ui.separator(width=ui.width(10), height=ui.height(0.5))

            with ui.row_layout():
                ui.header(label="Smooth")
                ui.button(label="Smooth", c=self.on_smooth, annotation="Shift: Detached Smooth")
                self.smooth_field = self.add_rate_controls(option_smooth_rate)

            with ui.row_layout():
                ui.header(label="")
                self.cb_distance_weighted = ui.check_box(label="Distance Weighted", v=load_option(option_distance_weighted), cc=functools.partial(save_option, option_distance_weighted))
                self.cb_keep_border = ui.check_box(label="Keep Border", v=load_option(option_keep_border), cc=functools.partial(save_option, option_keep_border))

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Average", c=self.on_average)
                self.average_field = self.add_rate_controls(option_average_rate)

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Neutral", c=self.on_neutral)
                self.neutral_field = self.add_rate_controls(option_neutral_rate)

            ui.separator(width=ui.width(10), height=ui.height(0.5))

            with ui.row_layout():
                ui.header(label="Func")
                ui.button(label="Reverse", c=self.on_reverse)
                ui.button(label="Reset", c=self.on_reset)
                ui.button(label="Unlock", c=self.on_unlock)
                ui.button(label="CleanUp", c=self.on_cleanup)

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Copy", c=self.on_copy)
                self.copy_label = ui.text(label="", width=ui.width(6), align="left")

            with ui.row_layout():
                ui.header(label="")
                ui.button(label="Paste", c=self.on_paste)
                self.copy_fields = [ui.eb_float(v=0.0, min=-1.0, max=1.0, step=0.001, cc=self.on_change_copy, dc=self.on_change_copy) for _ in AXES]

            ui.separator(width=ui.width(10), height=ui.height(0.5), style="none")

    def add_rate_controls(self, option):
        """連動するブレンド率のエディットボックスとスライダーを追加する.

        Args:
            option (tuple[str, float]): ブレンド率を保存する optionVar の名前と初期値

        Returns:
            str: エディットボックス
        """
        rate = load_option(option)

        def on_change_field(value):
            """エディットボックスの値を保存し、スライダーへ反映する.

            Args:
                value (float): ブレンド率
            """
            save_option(option, value)
            ui.set_value(slider, value)

        def on_change_slider(value):
            """スライダーの値を保存し、エディットボックスへ反映する.

            Args:
                value (float): ブレンド率
            """
            save_option(option, value)
            ui.set_value(field, value)

        field = ui.eb_float(v=rate, min=0.0, max=1.0, step=0.001, cc=on_change_field, dc=on_change_field)
        slider = ui.float_slider(value=rate, min=0.0, max=1.0, step=0.001, width=ui.width(4), cc=on_change_slider, dc=on_change_slider)

        return field

    def update_offset_ui(self):
        """Offset のエディットボックスとボタンを現在のモードに合わせる."""
        min_value, max_value = OFFSET_RANGES[self.mode]
        label_format = {MODE_ADD: "%+.1f", MODE_MUL: "%.1f", MODE_ROT: "%+.0f"}[self.mode]

        for axis in AXES:
            cmds.floatField(self.offset_fields[axis], e=True, minValue=min_value, maxValue=max_value, value=load_option(option_offsets[(self.mode, axis)]))

            for button, step in zip(self.offset_buttons[axis], OFFSET_STEPS[self.mode]):
                cmds.button(button, e=True, label=label_format % step)

    def on_change_mode(self, mode, *args):
        """Offset のモード変更ハンドラ.

        Args:
            mode (str): 変更後のモード
        """
        self.mode = mode
        save_option(option_mode, mode)
        self.update_offset_ui()

    def on_change_space(self, space, *args):
        """Space の変更ハンドラ.

        Args:
            space (str): 変更後の空間
        """
        self.space = space
        save_option(option_space, space)

    def on_change_offset(self, axis, value):
        """Offset のエディットボックスの変更ハンドラ.

        Args:
            axis (str): 変更された軸
            value (float): 変更後の値
        """
        save_option(option_offsets[(self.mode, axis)], value)

    def on_offset_field(self, axis, *args):
        """X / Y / Z ボタンのハンドラ. エディットボックスの値を適用する.

        Args:
            axis (str): 対象の軸
        """
        offset_normal(self.mode, axis, ui.get_value(self.offset_fields[axis]), space=self.space)

    def on_offset_step(self, axis, index, *args):
        """Offset の数値ボタンのハンドラ.

        Args:
            axis (str): 対象の軸
            index (int): 押されたボタンの番号
        """
        offset_normal(self.mode, axis, OFFSET_STEPS[self.mode][index], space=self.space)

    def on_spherize(self, rate, *args):
        """Spherize ボタンのハンドラ.

        Args:
            rate (float): ブレンド率
        """
        spherize_normal(rate, space=self.space)

    def on_smooth(self, *args):
        """Smooth ボタンのハンドラ. Shift で Detached Smooth になる."""
        smooth_normal(
            ui.get_value(self.smooth_field),
            distance_weighted=ui.get_value(self.cb_distance_weighted),
            detached=ui.is_shift(),
            keep_border=ui.get_value(self.cb_keep_border),
            space=self.space
        )

    def on_average(self, *args):
        """Average ボタンのハンドラ."""
        average_normal(ui.get_value(self.average_field), space=self.space)

    def on_neutral(self, *args):
        """Neutral ボタンのハンドラ."""
        neutral_normal(ui.get_value(self.neutral_field), space=self.space)

    def on_reverse(self, *args):
        """Reverse ボタンのハンドラ."""
        reverse_normal()

    def on_reset(self, *args):
        """Reset ボタンのハンドラ."""
        reset_normal(space=self.space)

    def on_unlock(self, *args):
        """Unlock ボタンのハンドラ."""
        unlock_normal()

    def on_cleanup(self, *args):
        """CleanUp ボタンのハンドラ."""
        cleanup_normal()

    def get_copy_values(self):
        """Copy のエディットボックスの値を取得する.

        Returns:
            list[float]: XYZ 成分
        """
        return [ui.get_value(field) for field in self.copy_fields]

    def set_copied_object(self, node):
        """Copy したオブジェクトを保持し、名前を表示する.

        Args:
            node (str or None): トランスフォームのフルパス。None で解除する
        """
        self.copied_object = om.MObjectHandle(get_dag_path(node).node()) if node else None
        cmds.text(self.copy_label, e=True, label=node.split("|")[-1] if node else "")

    def on_change_copy(self, *args):
        """Copy のエディットボックスの変更ハンドラ. 編集されていれば Copy したオブジェクトを解除し、エディットボックスの値を使う."""
        if self.get_copy_values() != self.copied_values:
            self.set_copied_object(None)

    def on_copy(self, *args):
        """Copy ボタンのハンドラ. オブジェクト選択ではオブジェクトを、コンポーネント選択では平均法線を保持する."""
        node = get_selected_object()

        if node:
            self.copied_values = self.get_copy_values()
            self.copied_normal = om.MVector(self.copied_values)
            self.set_copied_object(node)

            return

        normal = copy_normal(space=self.space)

        if normal is None:
            return

        for field, value in zip(self.copy_fields, normal):
            ui.set_value(field, value)

        self.copied_normal = normal
        self.copied_values = self.get_copy_values()
        self.set_copied_object(None)

    def on_paste(self, *args):
        """Paste ボタンのハンドラ. エディットボックスは桁が丸められるので、編集されていなければ Copy した値をそのまま使う."""
        self.on_change_copy()

        if self.copied_object:
            if not self.copied_object.isValid():
                cmds.warning("Copy したオブジェクトが見つかりません。もう一度 Copy してください")

                return

            transfer_normal(om.MDagPath.getAPathTo(self.copied_object.object()).fullPathName(), space=self.space)

            return

        values = self.get_copy_values()
        normal = self.copied_normal if values == self.copied_values else om.MVector(values)

        if normal.length() <= ZERO_LENGTH:
            cmds.warning("法線を Copy するか、XYZ の値を入力してください")

            return

        paste_normal(normal, space=self.space)


def main():
    """メイン関数."""
    NN_ToolWindow().create()


if __name__ == "__main__":
    main()
