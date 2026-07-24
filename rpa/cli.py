"""命令行入口：record / generate / play。

只依赖标准库，保证 `python -m rpa.cli --help` 在未安装第三方依赖时也能运行。
各子命令的真实实现在对应阶段（P1/P4/P5）接入，这里先做参数解析与骨架。
"""
from __future__ import annotations

import argparse
import shutil
import sys

from rpa import __version__


def generate_outputs(session, style: str = "runtime", rec_dir=None) -> None:
    """由 Session 生成回放脚本 + 参数模板（record -g 与 generate 子命令共用）。

    rec_dir：录制目录，写进脚本用**绝对路径**——生成脚本常从 IDE/任意目录运行，
    相对路径会让图像模板与分辨率适配静默失效。
    """
    from pathlib import Path

    from rpa.config import GENERATED_DIR

    name = session.session_id
    package_dir = GENERATED_DIR / name
    package_rec_dir = package_dir / "recordings"
    package_dir.mkdir(parents=True, exist_ok=True)

    if rec_dir:
        src = Path(rec_dir).resolve()
        dst = package_rec_dir.resolve()
        if src != dst and src.exists():
            package_rec_dir.mkdir(parents=True, exist_ok=True)
            for item in src.iterdir():
                target = package_rec_dir / item.name
                if item.is_dir():
                    if target.exists():
                        shutil.rmtree(target)
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)

    if style in ("raw", "both"):
        from rpa.generator.emit_raw import emit_raw
        p = package_dir / ("raw.py" if style == "both" else "run.py")
        p.write_text(emit_raw(session), encoding="utf-8")
        print(f"  生成 {p}")
    if style in ("runtime", "both"):
        from rpa.generator.emit_runtime import emit_runtime
        p = package_dir / "run.py"
        p.write_text(emit_runtime(session), encoding="utf-8")
        print(f"  生成 {p}")

    # P7：参数模板（JSON 列表，1 个元素=1 组参数；追加元素即批量执行）
    from rpa.generator.parameterize import params_rows
    rows = params_rows(session)
    if rows:
        import json
        p = package_dir / "params.json"
        if p.exists():
            print(f"  保留已有 {p}（不覆盖你改过的参数）")
        else:
            p.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  生成 {p}  ← 改这里换参数；往列表里追加对象即批量")


def cmd_record(args: argparse.Namespace) -> int:
    # 延迟导入：让 `--help` 等在未装 pynput 时也能运行
    from rpa.recorder.session import run_record
    session = run_record(out=args.out, name=args.name)
    if args.generate:
        # 生成失败不影响已落盘的 recording.json（随时可再手动 generate）
        try:
            from pathlib import Path
            from rpa.config import GENERATED_DIR

            output_root = GENERATED_DIR if args.out is None else Path(args.out)
            generate_outputs(session, style=args.style,
                             rec_dir=output_root / session.session_id / "recordings")
        except Exception as e:
            print(f"  ! 生成脚本失败（recording.json 已保存，可稍后手动 generate）：{e!r}")
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from pathlib import Path

    from rpa.model import Session
    generate_outputs(Session.load(args.input), style=args.style,
                     rec_dir=Path(args.input).parent)
    return 0


def cmd_enrich(args: argparse.Namespace) -> int:
    """对已有录制重跑 OCR 富化：锚点图(ocr_XX.png)都在录制目录里，无需重录。
    用途：录制时 OCR 服务没起 / 富化逻辑升级后（如锚点边缘参照）刷新旧录制。"""
    from pathlib import Path

    from rpa.model import Session
    from rpa.recorder.enrich import enrich_session

    path = Path(args.input)
    session = Session.load(path)
    # 旧 ocr 锚点由 enrich_session 逐步替换：某步富化失败/服务中断时保留它的旧锚点
    n = enrich_session(session, path.parent)
    session.save(path)
    print(f"■ 重富化完成：{n} 个点击步骤带 OCR 锚点 → {path}")
    print(f"  请重新生成脚本：python -m rpa.cli generate {path}")
    return 0


def cmd_play(args: argparse.Namespace) -> int:
    print(f"[play] (P5 待实现) 目标={args.target}")
    print("        将运行生成脚本，或直接解释 recording.json 回放。")
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    from rpa.ui.toolbar import main as toolbar_main
    return toolbar_main()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rpa", description="Windows 桌面录制+回放自动化工具")
    p.add_argument("-V", "--version", action="version", version=f"rpa {__version__}")
    sub = p.add_subparsers(dest="command", required=True,
                           metavar="{record,generate,enrich,play,gui}")

    pr = sub.add_parser("record", help="录制桌面操作，生成 recording.json")
    pr.add_argument("-o", "--out", default=None,
                    help="生成包根目录（默认使用 EngineConfig.generated_dir）")
    pr.add_argument("-n", "--name", default=None, help="本次录制名称（默认用时间戳）")
    pr.add_argument("-g", "--generate", action="store_true",
                    help="录制结束后直接生成回放脚本（等效于紧接着跑一次 generate）")
    pr.add_argument("--style", choices=["runtime", "raw", "both"], default="runtime",
                    help="配合 -g：脚本风格（默认 runtime）")
    pr.set_defaults(func=cmd_record)

    pg = sub.add_parser("generate", help="由 recording.json 生成回放脚本")
    pg.add_argument("input", help="recording.json 路径")
    pg.add_argument("--style", choices=["runtime", "raw", "both"], default="runtime",
                    help="脚本风格：运行时库（默认，无 UIA）/ 原生 pywinauto（旧数据兼容）/ 两者")
    pg.set_defaults(func=cmd_generate)

    pe = sub.add_parser("enrich", help="对已有录制重跑 OCR 富化（无需重录），完成后需重新 generate")
    pe.add_argument("input", help="recording.json 路径")
    pe.set_defaults(func=cmd_enrich)

    pp = sub.add_parser("play", help="回放生成脚本或直接解释 JSON")
    pp.add_argument("target", help="生成脚本(.py) 或 recording.json 路径")
    pp.set_defaults(func=cmd_play)

    gui = sub.add_parser("gui", help="启动置顶小工具栏")
    gui.set_defaults(func=cmd_gui)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
