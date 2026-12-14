"""Check goal action claims against successful, validated tool calls."""

import json
import re
from dataclasses import dataclass, field


def clean_goal_reply(text: str) -> str:
    text = text.replace("knowledge_first", "先学后练").replace("question_first", "先练后学")
    return re.sub(r"\*\*([「『].*?[」』])\*\*", r"\1", text)


@dataclass
class GoalTurnResults:
    message: str
    editing: bool = False
    awaiting_count: bool = False
    depth_selected: bool | None = None
    receipts: list[tuple[str, dict]] = field(default_factory=list)

    def observe(self, name: str, arguments: dict, result: str) -> None:
        if re.match(r"^[A-Z_]+:", result) and not result.startswith("ALREADY_SET:"):
            return
        try:
            data = json.loads(result)
        except (ValueError, TypeError):
            data = {}
        if isinstance(data, dict) and data.get("status") == "rejected":
            return
        self.receipts.append((name, arguments))

    def deficiencies(self, reply: str) -> list[str]:
        names = {name for name, _ in self.receipts}
        if self.depth_selected is False and re.search(
            r"(?:章节|大纲).{0,8}(?:正在|已经|已开始).{0,6}生成|已选(?:择|好)", reply
        ):
            return [
                "用户尚未点击深度卡片，仅推荐不代表已选择，章节尚未开始生成。请提示点击卡片选择，不得声称正在生成。"
            ]
        # Ordinary discussion, clarification and explicit refusal do not require a write.
        reply = reply.replace("已恢复回复", "回复恢复了")
        success = r"(?:已(?:经)?|都|已经帮你|为你).{0,8}(?:保存|设置|修改|删除|新增|移除|恢复|移动|加入|更新|安排|确认|记下|记住|记录|写入|写进|改成|调整|设为)|改好|设置好|存好|调出来|处理好|处理完|都完成|都做完|都改好"
        if not re.search(success, reply):
            return []
        request = self.message
        if re.search(r"未|没有|无法|不能", reply) and not re.search(r"已(?:经)?.{0,4}(?:改|设|存|移|删|新|恢)", reply):
            return []
        checks = [
            (
                bool(re.search(r"(?:每天|每日|时长).{0,18}(?:\d+|半小时|一小时)", request)),
                {"set_daily_minutes"},
                "每日时长",
            ),
            (
                bool(re.search(r"偏好|标签|长期|以后", request)),
                {"save_learning_preferences"} if self.editing else {"set_style_preference"},
                "学习偏好",
            ),
        ]
        if self.editing:
            point_tools = names.intersection({"save_knowledge_point", "delete_knowledge_points"})
            preferences_request = bool(re.search(r"偏好|标签", request))
            deleting = bool(re.search(r"移除|删除|去掉", request)) and not preferences_request
            updating = (
                bool(re.search(r"新增|添加|改名|重命名|移动|移到|恢复|替换|改为|改成", request))
                and not preferences_request
            )
            checks.extend(
                [
                    (
                        deleting and (not point_tools or bool(re.search(r"移除|删除|去掉", reply))),
                        {"delete_knowledge_points"},
                        "移除知识点",
                    ),
                    (
                        updating
                        and (
                            not point_tools
                            or bool(re.search(r"新增|添加|改名|重命名|移动|移到|恢复|替换|改为|改成", reply))
                        ),
                        {"save_knowledge_point"},
                        "修改知识点",
                    ),
                ]
            )
            if (
                re.search(r"已.{0,4}移[动到]", reply)
                and "save_knowledge_point" in names
                and not any(
                    name == "save_knowledge_point" and ("chapter_index" in args or "order_index" in args)
                    for name, args in self.receipts
                )
            ):
                return ["本轮没有提交位置变更，不能声称已移动。请执行位置修改。"]
        elif self.awaiting_count:
            checks.append(
                (bool(re.search(r"首次|第一天|确认卡|\d+题", reply)), {"set_initial_question_count"}, "首次题量")
            )
        missing = [label for required, tools, label in checks if required and not names.intersection(tools)]
        return (
            [
                f"本轮未实际执行：{'、'.join(missing)}。请调用对应工具；不能用文字代替执行。"
                f"本轮已执行：{', '.join(sorted(names)) or '无'}，不要重复这些操作。"
            ]
            if missing
            else []
        )
