"""追问最终回复 JSON 解析辅助函数单元测试 (dispute._strip_code_fence / _parse_follow_up_json)。

纯单元测试, 不触库, 无 fixture (遵循 sync 测试独立成文件的约定)。
"""

import pytest
from app.schemas.ai_response import FollowUpResponse
from app.services.dispute import _parse_follow_up_json, _strip_code_fence
from pydantic import ValidationError


def test_strip_code_fence_plain_json():
    text = '{"response": "ok", "off_topic": false}'
    assert _strip_code_fence(text) == text


def test_strip_code_fence_with_fence():
    text = '```json\n{"response": "ok", "off_topic": false}\n```'
    assert _strip_code_fence(text) == '{"response": "ok", "off_topic": false}'


def test_strip_code_fence_with_surrounding_text():
    text = '好的, 我的回答如下:\n{"response": "ok", "off_topic": true}\n希望帮到你!'
    assert _strip_code_fence(text) == '{"response": "ok", "off_topic": true}'


def test_strip_code_fence_empty():
    assert _strip_code_fence("") == ""
    assert _strip_code_fence(None) == ""


def test_parse_follow_up_json_plain():
    data = _parse_follow_up_json('{"response": "因为复利计息基数在变。", "off_topic": false}')
    assert isinstance(data, FollowUpResponse)
    assert data.response == "因为复利计息基数在变。"
    assert data.off_topic is False


def test_parse_follow_up_json_fenced():
    data = _parse_follow_up_json('```json\n{"response": "正解", "off_topic": true}\n```')
    assert data.response == "正解"
    assert data.off_topic is True


def test_parse_follow_up_json_nested_braces_in_string():
    data = _parse_follow_up_json('前缀 {"response": "公式是 {本金}*(1+r)^n", "off_topic": false} 后缀')
    assert data.response == "公式是 {本金}*(1+r)^n"


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        '{"response": "只给了正文"}',
        '{"off_topic": false}',
        '{"response": "", "off_topic": false}',
        '{"response": "  ", "off_topic": false}',
        '{"response": "需要布尔值", "off_topic": "false"}',
        '{"response": "需要布尔值", "off_topic": 0}',
        '{"response": "不允许额外字段", "off_topic": false, "extra": true}',
    ],
)
def test_parse_follow_up_json_rejects_invalid_fields(raw):
    with pytest.raises(ValidationError):
        _parse_follow_up_json(raw)


def test_parse_follow_up_json_invalid_raises():
    with pytest.raises(ValueError):  # json.JSONDecodeError 是 ValueError 子类
        _parse_follow_up_json("这不是 JSON")
    with pytest.raises(ValueError, match="empty response"):
        _parse_follow_up_json("")
