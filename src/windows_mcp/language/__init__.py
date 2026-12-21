"""Text the server shows the model: its instructions and each tool's description.

One JSON file per language, named by the language part of the Windows display
language tag (``en.json``, ``zh.json``). A file holds ``variants``; each lists the
tags it serves and the text for them::

    {"language": "zh", "variants": [
        {"tags": ["zh-CN", "zh-SG"], "instructions": "...", "tools": {...}},
        {"tags": ["zh-TW", "zh-HK", "zh-MO"], "instructions": "...", "tools": {...}}]}

``"*"`` serves every tag of the language that no variant lists, so ``en.json``
needs only ``["*"]`` for en-US, en-GB and the rest. A tag takes the variant that
lists it, else the ``"*"`` variant; a file without ``"*"`` (Chinese, whose
variants are different scripts) sends unlisted tags straight to English, so one
script never stands in for another.

A variant may be partial. Text it leaves out comes from the ``"*"`` variant of
the same file, then from ``en.json``, which holds the English text the code
registers. ``tools`` maps a tool name to ``{"description": ..., "params":
{parameter: description}}``.
"""

import ctypes
import json
import logging
from dataclasses import dataclass, field
from importlib import resources

logger = logging.getLogger(__name__)

ENGLISH = "en"
AUTO = "auto"
# LOCALE_NAME_MAX_LENGTH in WinNls.h.
_LOCALE_NAME_MAX_LENGTH = 85


def display_language() -> str:
    """Return the Windows display language as a tag such as ``zh-CN``.

    GetUserDefaultUILanguage is the language Windows shows its own UI in for this
    user, so window titles, buttons and Start menu names are in it. Falls back to
    ``en`` when it cannot be read.
    """
    try:
        kernel32 = ctypes.windll.kernel32
        lang_id = kernel32.GetUserDefaultUILanguage()
        buffer = ctypes.create_unicode_buffer(_LOCALE_NAME_MAX_LENGTH)
        if kernel32.LCIDToLocaleName(lang_id, buffer, _LOCALE_NAME_MAX_LENGTH, 0):
            return buffer.value
    except AttributeError, OSError:
        logger.debug("Could not read the Windows display language", exc_info=True)
    return ENGLISH


def resolve(setting: str) -> str:
    """Turn the ``language`` setting into a tag: ``auto`` reads the display language."""
    return display_language() if setting.lower() == AUTO else setting


@dataclass(frozen=True)
class Text:
    """The text for one language tag, complete: English fills every gap."""

    tag: str
    instructions: str
    descriptions: dict[str, str] = field(default_factory=dict)
    params: dict[str, dict[str, str]] = field(default_factory=dict)


# The tag the on-screen prompts are shown in; "" reads the display language.
_gui_tag = ""


def set_gui_tag(tag: str) -> None:
    """Choose the language of the on-screen prompts; ``auto`` reads the display language."""
    global _gui_tag
    _gui_tag = resolve(tag)


def gui_tag() -> str:
    """The tag the on-screen prompts are shown in."""
    return _gui_tag or display_language()


def gui_text(tag: str) -> dict[str, str]:
    """The prompt text a translation supplies for a tag, by key.

    The code registers each prompt in English, so a missing key or language
    returns nothing and the caller keeps its English text.
    """
    language = tag.split("-")[0].lower()
    data = _read(language) if language != ENGLISH else None
    if not data:
        return {}
    found: dict[str, str] = {}
    # A tag's own variant wins over ``"*"``, so merge the general one first.
    for variant in reversed(_variants_for(data, tag)):
        for key, value in variant.get("gui", {}).items():
            if isinstance(value, str) and value:
                found[key] = value
    return found


def _read(language: str) -> dict | None:
    """Load ``<language>.json`` from this package, or None when there is none."""
    path = resources.files(__name__).joinpath(f"{language}.json")
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _variants_for(data: dict, tag: str) -> list[dict]:
    """The variants a tag reads, most specific first: its own, then ``"*"``."""
    exact = star = None
    for variant in data.get("variants", []):
        tags = [t.lower() for t in variant.get("tags", [])]
        if tag.lower() in tags:
            exact = variant
        if "*" in tags:
            star = variant
    chosen = [exact, star] if exact is not star else [exact]
    return [variant for variant in chosen if variant is not None]


def text_for(tag: str) -> Text | None:
    """Return the text for a tag, or None when it is plain English.

    None means nothing differs from what the code registers, so there is nothing
    to apply.
    """
    english = _variants_for(_read(ENGLISH), "*")[0]
    language = tag.split("-")[0].lower()
    data = _read(language) if language != ENGLISH else None
    layers = _variants_for(data, tag) if data else []
    if not layers:
        return None
    layers.append(english)

    def first(*path: str) -> str:
        for layer in layers:
            value = layer
            for key in path:
                value = value.get(key) if isinstance(value, dict) else None
            if isinstance(value, str) and value:
                return value
        raise KeyError("/".join(path))  # en.json holds every entry

    descriptions: dict[str, str] = {}
    params: dict[str, dict[str, str]] = {}
    for name, tool in english["tools"].items():
        descriptions[name] = first("tools", name, "description")
        params[name] = {
            param: first("tools", name, "params", param) for param in tool.get("params", {})
        }
    return Text(
        tag=tag, instructions=first("instructions"), descriptions=descriptions, params=params
    )


# Some clients put even unloaded tools' descriptions in every model request.
# Keep the full parameter schemas and put the common safeguards in instructions.
_VIRTUAL_ZH = {
    "ControlStatus": "查控制权和 desktop_queue 排位。disabled 仅表示未启用人机协调。release=true 归还控制权。",
    "DisplayInventory": "列显示器编号、边界、工作区、DPI 和缩放。",
    "Snapshot": "全局控件树及编号，浏览器用 use_dom，需截图才开 use_vision。可限 display 或 region。",
    "Screenshot": "截图和窗口摘要。region=[左,上,右,下]，display 从 0 起。save_path 不覆盖。",
    "WindowState": "读窗口控件增量。已知名称用 query 子串筛选，按 #编号 和 rev 操作。diff=false 刷新，include_screenshot 附图。",
    "Click": "按 loc=[x,y] 或 Snapshot 的 label 左键单击。",
    "Type": "按 loc 或 label 填值。覆盖用 clear=true，插入指定 caret_position=start/end。禁止同时提交，核实后再回车。",
    "Move": "按 loc 或 label 标记虚拟指针，不移动系统鼠标。",
    "Scroll": "在 loc、label 或上次 Move 处滚动。横向用 horizontal 和 left/right。",
    "Shortcut": "向前台发送按键组合，如 ctrl+s。先核实焦点。",
    "Wait": "等待指定秒数，可用小数。",
    "WaitFor": "本机等条件 text_exists、active_window、element_exists、element_enabled 或 focused_element，按需传 text、window_name。",
    "Batch": (
        '绑定唯一 window，整批排队。steps 如 [{"op":"shortcut","shortcut":"ctrl+s"},{"op":"wait","duration":1}]。'
        "优先 click_idx(index,rev)，重名用 index 消歧。return_state=true 取增量。type/paste 需 loc。"
        "支持 click、click_text、wait_text、move、scroll、switch、ensure_window、invoke_text、expand_text、"
        "set_value、read、expect、if_text、while_not_text、yield。recipe_action=list/get/delete，save_recipe 会覆盖。"
        "管理员操作须明确授权。遇 ESC_ABORT 立即停止，不重试。"
    ),
}


async def apply(mcp, text: Text) -> None:
    """Show the model ``text``: the server instructions and every registered tool.

    Tools removed by the tool filter are not registered, so they are skipped.
    """
    from windows_mcp.desktop import virtual_pointer
    from windows_mcp.infrastructure.activity import compact

    brief = compact() and text.tag in ("zh-CN", "zh-SG")
    virtual = virtual_pointer.enabled()
    descriptions = _VIRTUAL_ZH if brief and virtual else {}
    mcp.instructions = text.instructions
    if brief and virtual:
        mcp.instructions = (
            "先用 WindowState，窗口变化刷新编号。连续动作用 Batch，等待用 WaitFor。"
            "按需局部截图，按 Origin 和 Scale 换算。破坏性操作先确认。"
            "ESC_ABORT 或用户接管立即停手勿重试。启用协调时结束或等用户前 ControlStatus(release=true)。"
            "虚拟指针只操作前台可见控件，禁悬停、拖拽、右键、连击。键盘和焦点共享。"
            "Batch 失焦每3秒检查，最多15秒，超时勿重放。中间批 return_to_client=false，末批默认返回。"
        )
    elif brief:
        mcp.instructions = (
            "仅使用已开放工具。先用 WindowState 按窗口读取增量；需要完整树时 diff=false。"
            "连续确定动作合并为 Batch，按需 return_state=true；等待用 WaitFor，避免轮询截图。"
            "图像仅在视觉判断时请求，优先局部截图，按 Origin 和 Scale 换算坐标。"
            "窗口变化后刷新编号；遇 ESC_ABORT 或用户接管立即停手，不重试。"
            "启用控制协调时，结束或等用户前调用 ControlStatus(release=true)。破坏性操作须先确认。"
        )
    if virtual and not brief:
        mcp.instructions += (
            " 虚拟指针模式只支持前台可见控件，Move 仅标记，不悬停。"
            "优先用 UIA 和明确坐标，禁止拖拽、右键、连击。键盘和焦点仍共享。Batch 失焦每3秒检查，最多等15秒。中间批设 return_to_client=false，末批默认返回客户端。超时勿重放。"
        )
    for tool in await mcp.list_tools():
        if tool.name not in text.descriptions:
            continue
        tool.description = descriptions.get(tool.name, text.descriptions[tool.name])
        properties = tool.parameters.get("properties", {})
        for param, description in text.params[tool.name].items():
            if param in properties:
                properties[param]["description"] = description
    logger.info("Tool text language: %s", text.tag)
