import re

import maya.cmds as cmds

import nnutil.ui as ui


window_name = "NN_JointLabelEditor"

# joint.side の値
JOINT_SIDE_CENTER = 0
JOINT_SIDE_LEFT = 1
JOINT_SIDE_RIGHT = 2

# joint.type の Other
JOINT_TYPE_OTHER = 18

field_width = ui.width(3) + ui.width(4) + ui.width(4)
replace_label_width = 32


def _short_name(joint):
    """パスとネームスペースを除いたジョイント名を返す

    Args:
        joint (str): ジョイントのパス

    Returns:
        str: パスとネームスペースを除いた名前
    """
    return joint.split("|")[-1].rpartition(":")[2]


def _compile(pattern, title):
    """正規表現をコンパイルする。空欄なら None、不正なら警告して例外を投げる

    Args:
        pattern (str): 正規表現
        title (str): 警告に表示する入力欄の名前

    Returns:
        re.Pattern or None: コンパイルした正規表現。空欄なら None
    """
    if not pattern:
        return None

    try:
        return re.compile(pattern)

    except re.error as e:
        cmds.warning(f"{title}が正規表現として不正です: {e}")
        raise


def set_lr_labels(joints, left_pattern, right_pattern, search_pattern, replacement):
    """ジョイント名がパターンにマッチしたジョイントの side を Left / Right にし、type を Other、otherType をジョイント名を置換した文字列にする

    どちらにもマッチしないジョイントは変更しない。両方にマッチしたジョイントは判断できないので変更せず警告する。
    置換パターンが空欄なら、ジョイント名をそのまま otherType にする。

    Args:
        joints (list[str]): 対象のジョイント
        left_pattern (str): side を Left にするジョイント名の正規表現。空欄ならどのジョイントにもマッチしない
        right_pattern (str): side を Right にするジョイント名の正規表現。空欄ならどのジョイントにもマッチしない
        search_pattern (str): otherType を作るためにジョイント名から置換する部分の正規表現
        replacement (str): 置換後の文字列
    """
    try:
        left_re = _compile(left_pattern, "Left条件パターン")
        right_re = _compile(right_pattern, "Right条件パターン")
        search_re = _compile(search_pattern, "Other Type 置換パターン")

    except re.error:
        return

    conflicts = []

    for joint in joints:
        name = _short_name(joint)
        is_left = bool(left_re and left_re.search(name))
        is_right = bool(right_re and right_re.search(name))

        if is_left and is_right:
            conflicts.append(name)
            continue

        if not is_left and not is_right:
            continue

        other_type = search_re.sub(replacement, name) if search_re else name
        cmds.setAttr(joint + ".side", JOINT_SIDE_LEFT if is_left else JOINT_SIDE_RIGHT)
        cmds.setAttr(joint + ".type", JOINT_TYPE_OTHER)
        cmds.setAttr(joint + ".otherType", other_type, type="string")

    if conflicts:
        cmds.warning("Left / Right 両方の条件にマッチしたため変更しませんでした: %s" % ", ".join(conflicts))


def set_center_labels(joints):
    """ジョイントの side を Center、type を Other にする。otherType は変更しない

    Args:
        joints (list[str]): 対象のジョイント
    """
    for joint in joints:
        cmds.setAttr(joint + ".side", JOINT_SIDE_CENTER)
        cmds.setAttr(joint + ".type", JOINT_TYPE_OTHER)


def clear_other_types(joints):
    """ジョイントの otherType を空にする

    Args:
        joints (list[str]): 対象のジョイント
    """
    for joint in joints:
        cmds.setAttr(joint + ".otherType", "", type="string")


class JointLabelEditor(object):

    def __init__(self):
        self.window = window_name
        self.title = "Joint Label Editor"

    def create(self):
        if cmds.window(self.window, exists=True):
            cmds.deleteUI(self.window, window=True)

        cmds.window(self.window, title=self.title, maximizeButton=False, minimizeButton=False, sizeable=False, resizeToFitChildren=True)
        self.layout()
        cmds.showWindow(self.window)

    def layout(self):
        cmds.frameLayout(labelVisible=False, marginWidth=10, marginHeight=10)

        with ui.column_layout(rowSpacing=2):
            cmds.text(label="Left条件パターン", align="left")
            self.eb_left = ui.eb_text(width=field_width)
            cmds.text(label="Right条件パターン", align="left")
            self.eb_right = ui.eb_text(width=field_width)
            cmds.text(label="Other Type 置換パターン", align="left")
            with ui.row_layout(numberOfColumns=2):
                cmds.text(label="from:", width=replace_label_width, align="left")
                self.eb_search = ui.eb_text(width=field_width - replace_label_width)

            with ui.row_layout(numberOfColumns=2):
                cmds.text(label="to:", width=replace_label_width, align="left")
                self.eb_replacement = ui.eb_text(width=field_width - replace_label_width)
            cmds.text(label="")

            with ui.row_layout():
                ui.button(label="LRラベル設定", width=ui.width(3), c=self.onSetLR)
                ui.button(label="すべてCに設定", width=ui.width(4), c=self.onSetCenter)
                ui.button(label="OtherTypeを消去", width=ui.width(4), c=self.onClearOtherType)

        cmds.setParent("..")

    def _run(self, func, *args):
        """選択ジョイントに対して func を 1 回のアンドゥで戻せるように実行する

        Args:
            func (function): 第 1 引数にジョイントのリストを受け取る関数
            *args: func に渡す残りの引数
        """
        joints = cmds.ls(selection=True, type="joint", long=True)

        if not joints:
            cmds.warning("ジョイントを選択して下さい")

            return

        cmds.undoInfo(openChunk=True)

        try:
            func(joints, *args)

        finally:
            cmds.undoInfo(closeChunk=True)

    def onSetLR(self, *args):
        self._run(set_lr_labels, ui.get_value(self.eb_left), ui.get_value(self.eb_right), ui.get_value(self.eb_search), ui.get_value(self.eb_replacement))

    def onSetCenter(self, *args):
        self._run(set_center_labels)

    def onClearOtherType(self, *args):
        self._run(clear_other_types)


def main():
    JointLabelEditor().create()
