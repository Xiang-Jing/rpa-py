"""脚本生成层（P4 / P7 实现）。

流水：Normalize（去抖/合并连续输入/裁剪过长等待）→ Parameterize（识别可参数化输入）
      → 两个 Jinja2 emitter：
        - emit_runtime：运行时库版（简洁，兜底封装在 rpa.runtime 内）
        - emit_raw    ：原生 pywinauto/pyautogui 版（直白，兜底展开进脚本）
两者同源于 recording.json，互不影响。
"""
