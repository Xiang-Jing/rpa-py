"""模型层冒烟测试（stdlib only，无需 pytest / 第三方依赖）。

跑法：  python -m tests.smoke_model
验证：  加载示例 recording.json → 断言结构 → 存盘再加载（round-trip）→ 一致。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from rpa.model import Session

# 夹具随测试入库（recordings/ 在 .gitignore 里，放那儿会被清理误删）
EXAMPLE = Path(__file__).resolve().parent / "fixtures" / "recording.json"


def check(sess: Session) -> None:
    assert sess.session_id == "20260630_153012_a1b2", sess.session_id
    assert len(sess.steps) == 7, len(sess.steps)

    # 窗口激活步
    assert sess.steps[0].action == "window_activate"
    assert sess.steps[0].locator_hint == "poor_uia"

    # 点击「搜索」：6 条定位候选，第 1 条是 uia_auto_id
    s1 = sess.steps[1]
    assert s1.action == "click"
    assert s1.target is not None and len(s1.target.locators) == 6
    assert s1.target.locators[0].kind == "uia_auto_id"
    assert s1.target.locators[0].auto_id == "btnSearch"
    # 控件路径应被解析为 (str, int) 元组
    assert s1.target.locators[2].control_path == [("Pane", 0), ("ToolBar", 0), ("Button", 2)]

    # 输入步：参数化标记
    s2 = sess.steps[2]
    assert s2.action == "input" and s2.value == "688697.SH"
    assert s2.param is not None and s2.param.is_param and s2.param.name == "stock_code"
    assert s2.input_method == "uia_value"
    # 嵌套 NameMatch 解析
    assert sess.steps[4].action == "select" and sess.steps[4].value == "买入"


def main() -> int:
    assert EXAMPLE.exists(), f"示例文件不存在: {EXAMPLE}"
    sess = Session.load(EXAMPLE)
    check(sess)

    # round-trip：存盘 → 再加载 → 再断言
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "rt.json"
        sess.save(out)
        again = Session.load(out)
        check(again)

    print(f"OK  session_id={sess.session_id}  steps={len(sess.steps)}  round-trip 一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
