"""录制后 OCR 富化：对每个点击步的锚点图做 OCR，补上文本定位锚点 + 行标签。

设计：录制过程只截图、零网络调用（不卡手、不丢事件）；录制结束后统一跑本阶段：
  1. 对 ocr_XX.png（点击点周边）做 OCR，取**离点击点最近**的文本行；
  2. 命中 → 插入 ocr locator（文本 + 点击点相对文本中心的偏移）到候选链最前；
  3. 用该文本行 bbox 从锚点图里精修图像模板 tpl_XX.png（比盲截小块更贴合控件边界）。

OCR 服务失败：打印一次并放弃剩余步骤——已有 image/relative_coord/raw 锚点不受影响。
ocr_items_fn 可注入（假实现单测；默认走 rpa.runtime.ocr_anchor 直连 OCR/V2）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional

from rpa.model import Locator, Session

# 用文本行 bbox 精修模板时四周留白（像素）
_PAD = 6


def enrich_session(session: Session, rec_dir,
                   ocr_items_fn: Optional[Callable] = None) -> int:
    """给 session 里的点击步骤补 OCR 文本锚点。返回补上的步骤数。原地修改。"""
    if ocr_items_fn is None:
        from rpa.runtime.ocr_anchor import ocr_image_items
        ocr_items_fn = ocr_image_items
    from rpa.runtime.ocr_anchor import (
        is_option_like_text, is_stable_anchor_text, is_weak_anchor_text,
        nearest_item, ref_point,
    )

    rec_dir = Path(rec_dir)
    todo = [s for s in session.steps
            if s.action in ("click", "right_click")
            and s.anchor_shot and s.anchor_click and s.target]
    if not todo:
        return 0

    print(f"· OCR 富化：{len(todo)} 个点击步骤…")
    done = 0
    ocr_ok = True
    for s in todo:
        path = rec_dir / s.anchor_shot
        if not path.is_file():
            continue
        try:
            items = ocr_items_fn(path)
        except Exception as e:
            print(f"  ! OCR 服务不可用，跳过剩余富化（已有图像/坐标锚点不受影响）：{e!r}")
            ocr_ok = False
            break
        px, py = s.anchor_click
        w = s.target.window
        in_popup = bool(w) and not (getattr(w, "title", None)
                                    or getattr(w, "title_re", None))
        # 只在「稳定文本」里找锚点：涨跌幅/时钟/成交额等动态数字回放时必错。
        # 例外：点击点**落在文字框内**——用户刻意点了这段文字（下拉的 "2024" 选项/
        # 数字页签），它是点击的语义目标，也是点击参数化(pick_N)的值来源。
        # 次一级例外「同行命中」：下拉/列表/菜单是整行点击目标，点击常落在文字
        # bbox 侧旁的行内空白（点 "2025" 行时偏右十几像素）——垂直落在行内、
        # 水平距边缘一个容差内也算点了它；但文本须像选项值（is_option_like_text）
        # 或本身稳定，防止把旁边的行情数字捡进来。
        # 优先级：框内 ＞ 同行 ＞ 附近的稳定文本。
        def _clicked_on(i) -> bool:
            x1, y1, x2, y2 = i.bbox
            return x1 <= px <= x2 and y1 <= py <= y2

        def _row_hit(i) -> bool:
            x1, y1, x2, y2 = i.bbox
            h = max(y2 - y1, 8.0)
            if in_popup:
                # 弹层（下拉列表）行**无缝平铺**：越过文字 bbox 即是邻行——被点行
                # 常因悬停高亮读不出，垂直放宽会锚到邻行（真实事故：点'年报'
                # 锚到上一行'三季' dy=+10，参数值录反）→ 严格 bbox 包含
                if not y1 <= py <= y2:
                    return False
            elif not (y1 - 0.5 * h) <= py <= (y2 + 0.5 * h):
                # 垂直放宽半个行高：行的可点击区比文字 bbox 高，点击常落在行内边距
                # 上（真实案例：点"欧元"行时比文字顶边高 3px）
                return False
            # 水平容差放宽到 3×行高（下限 48px）：下拉行远宽于文字，点击常落在
            # 文字右侧空白（真实案例：点"2023"行时距右边缘 27px，旧容差 24 差 3px）
            tol = max(48.0, 3.0 * h)
            return (x1 - tol) <= px <= (x2 + tol) and \
                (is_option_like_text(i.text) or is_stable_anchor_text(i.text))

        on = [i for i in items if _clicked_on(i)] or [i for i in items if _row_hit(i)]
        # 弹层内不做「附近稳定文本」兜底：邻行文字做锚点=回放点错行。
        # 兜底限垂直 ±48px：占位符不在（输入框已聚焦/有内容）时曾捞到点击下方
        # 63px 的**新闻滚动条**当锚点——动态内容回放必失效，宁可只留图像/坐标
        cands = on if on else ([] if in_popup
                               else [i for i in items
                                     if is_stable_anchor_text(i.text)
                                     and abs(i.center[1] - py) <= 48])
        it = nearest_item(cands, (px, py))
        if it is None:
            # OCR 正常返回但没有合格候选：**清掉旧锚点**——重富化幂等的关键，
            # 判定收紧后（弹层严格行命中/兜底垂直上限）必须能撤回旧的坏锚点
            # （真实事故：新闻条锚点重富化后仍留在 recording.json 里）。
            # "保留旧锚点"只适用于 OCR 服务中断（上面的 break 分支）
            s.target.locators = [lo for lo in s.target.locators
                                 if lo.kind != "ocr"]
            if in_popup:
                print(f"  [{s.index}] 弹层内被点行读不出（悬停高亮）→ 不记 OCR 锚点，"
                      f"选值靠显示值回读")
            else:
                print(f"  [{s.index}] 点击点附近无可用文字 → 该步无 OCR 锚点，"
                      f"仅图像/坐标回放，不可参数化")
            continue
        text = it.text.strip()
        if is_weak_anchor_text(text):
            # 单符号锚点（日期清空钮⊗被 OCR 读成 '+' 等）有害无益：满屏行情数字
            # 都"包含"它，回放必误匹配点去状态栏。清掉旧锚点（重富化幂等），走图像/坐标
            s.target.locators = [lo for lo in s.target.locators if lo.kind != "ocr"]
            print(f"  [{s.index}] 点中的是单符号 {text!r}（清空钮/箭头类）→ 不记 OCR 锚点"
                  f"（行情数字必包含它），该步走图像/坐标回放")
            continue
        if not (is_stable_anchor_text(text) or is_option_like_text(text)):
            # 点中的是动态行情/时间样文本（-1.84% / 16:42:25 / 11924亿）：回放时
            # 值必已变化——要么找不到，要么碎片伪命中点去别处（状态栏同款数字）。
            # 清掉旧锚点（重富化幂等），该步走图像/坐标
            s.target.locators = [lo for lo in s.target.locators if lo.kind != "ocr"]
            print(f"  [{s.index}] 点中的文字 {text!r} 是动态数字/时间样文本 → "
                  f"不记 OCR 锚点（回放时值已变化），该步走图像/坐标回放")
            continue
        # 「选项点击」判定：点中的文字 + 它是纵向对齐列的一员（下拉/列表/菜单/单选列
        # 的长相）。组合框显示值/确定取消按钮/字段标签没有这种列结构。只有选项点击
        # 值得参数化（pick/year 等），其余点击不再生成参数（用户反馈 pick_N 太乱）。
        s.option_click = bool(on) and _is_list_member(items, it)

        # 偏移参照：点击落在文字 bbox 左/右侧（树形展开器/复选框等文字旁小控件）
        # 用最近边缘中点；落在文字内用中心。边缘对回放时的 OCR 行合并不敏感。
        x1, _y1, x2, _y2 = it.bbox
        side = "left" if px < x1 else ("right" if px > x2 else "center")
        rx, ry = ref_point(it, side)
        # 富化成功才替换该步旧的 ocr 锚点（重富化幂等；中途失败的步骤保留旧锚点）
        s.target.locators = [lo for lo in s.target.locators if lo.kind != "ocr"]
        s.target.locators.insert(0, Locator(
            kind="ocr", text=text, match="contains",
            offset=[int(px - rx), int(py - ry)],
            offset_from=side if side != "center" else None,
        ))
        _refine_template(s, rec_dir, it, (px, py))
        done += 1
        note = f" from={side}" if side != "center" else ""
        opt = "  [选项→参数化]" if s.option_click else ""
        print(f"  [{s.index}] ocr 锚点: {text!r}  offset=({int(px - rx)},{int(py - ry)}){note}{opt}")
    if ocr_ok:
        _enrich_row_labels(session, rec_dir, ocr_items_fn)
        _enrich_option_values(session, rec_dir, ocr_items_fn)
    return done


# 占位符样文本（"请选择日期"/"请输入代码"）不能当行标签
_PLACEHOLDER = re.compile(r"^(请|点击)")


def _enrich_row_labels(session: Session, rec_dir: Path, ocr_items_fn) -> None:
    """给点击步骤补「行/组标签」——结构化参数（业务 JSON 的 params 键）的来源。

    整窗 OCR 一次后分两种情形：
      1. 点击在「参数编辑器」弹窗内 → **分组标签**：组标签在弹窗最左列且垂直
         居中于组，组边界对称递推（adapters.param_editor.dialog_group_label，
         与回放 edit_row 共用同一套布局不变量）——比条带猜测
         可靠（复合组的条带会捞到单选文字/相邻组标签，真实事故：去年中报/
         使用多报告期被当成了键）；
      2. 弹窗外 → 点击左侧条带里同行最左稳定文本（±34px），没有再放宽 ±110px。
    失败静默跳过——行标签只服务结构化生成，缺了退回线性脚本。
    """
    from rpa.runtime.ocr_anchor import is_stable_anchor_text
    for s in session.steps:
        if s.action not in ("click", "right_click", "double_click") \
                or not s.screenshot or not s.target or not s.target.raw_coord:
            continue
        try:
            rect = s.target.window.rect if s.target.window else None
            s.row_label = _row_label_at(rec_dir / s.screenshot,
                                        s.target.raw_coord, ocr_items_fn,
                                        is_stable_anchor_text, rect)
            if s.row_label:
                print(f"  [{s.index}] 行标签: {s.row_label!r}")
        except Exception:
            continue


def _row_label_at(shot_path: Path, xy, ocr_items_fn, is_stable,
                  win_rect=None) -> Optional[str]:
    import os
    import tempfile
    from PIL import Image

    from rpa.adapters.param_editor import dialog_group_label, find_dialog_box
    x, y = int(xy[0]), int(xy[1])
    with Image.open(shot_path) as img:
        w, h = img.size
        wl, wt, wr, wb = win_rect if win_rect else (0, 0, w, h)
        wl, wt = max(0, wl), max(0, wt)
        wr, wb = min(w, wr), min(h, wb)
        crop = img.crop((wl, wt, wr, wb))
        fd, path = tempfile.mkstemp(prefix="rpa_row_", suffix=".png")
        os.close(fd)
        crop.save(path)
    try:
        items = ocr_items_fn(path)
    finally:
        try:
            os.remove(path)
        except Exception:
            pass
    cx, cy = x - wl, y - wt                       # 窗口裁剪坐标系

    box = find_dialog_box(items)
    if box is not None:
        lbl = dialog_group_label(items, box, (cx, cy))
        if lbl:
            return lbl

    # 弹窗外（或分组失败）：点击左侧条带，同行最左稳定文本 → 放宽垂直
    pool_all = [i for i in items
                if is_stable(i.text) and not _PLACEHOLDER.match(i.text.strip())
                and cx - 560 <= i.bbox[0] and i.bbox[2] <= cx - 6
                and abs(i.center[1] - cy) <= 110]
    if not pool_all:
        return None
    on_row = [i for i in pool_all if i.bbox[1] <= cy + 34 and i.bbox[3] >= cy - 34
              and i.bbox[1] <= cy + 8 and i.bbox[3] >= cy - 8]
    pool = on_row or pool_all
    best = min(pool, key=lambda i: (i.bbox[0], abs(i.center[1] - cy)))
    return best.text.strip()


def _enrich_option_values(session: Session, rec_dir: Path, ocr_items_fn) -> None:
    """拾取步的「选值回读」：选完后 opener 位置的组合框显示值=所选值。两种形态：

    ① 无标题弹层里的点击（老模块的 ComboLBox 下拉）——上一个点击（须在带标题
      窗口里）即 opener；
    ② **同窗口内的下拉**（新模块 CEF 渲染，下拉不弹独立窗口）——上一击=opener，
      要求本击在其下方（dy 12..280、|dx|≤170，下拉向下展开），且 opener 位置的
      显示值在本击前后**发生了变化**——选择语义的铁证：点单选/无关点击不会改变
      别处的显示值。真实事故：新模块点'人民币'被就近锚到'原始币种'（dy=26）且
      非弹层无结构信号 → 币种整组被静默丢弃。

    悬停高亮常让被点行 OCR 读不出——锚点缺失，或（更糟）就近锚到**邻行**
    （点'年报'锚到上一行'三季'，参数值录反）。回读值是所选值最可靠的证据。
    失败静默跳过：option_value 缺了退回锚点/row_label。"""
    from rpa.runtime.ocr_anchor import is_option_like_text, is_weak_anchor_text
    steps = session.steps
    for s in steps:
        if getattr(s, "option_value", None):
            s.option_value = None                 # 重富化幂等：全部重新推导
    for i, s in enumerate(steps):
        if s.action != "click" or not s.target or not s.target.window:
            continue
        pi = next((j for j in range(i - 1, -1, -1)
                   if steps[j].action in ("click", "right_click", "double_click")),
                  None)
        if pi is None:
            continue
        opener = steps[pi]
        if not opener.target or not opener.target.raw_coord \
                or not opener.target.window:
            continue
        ow = opener.target.window
        if not (getattr(ow, "title", None) or getattr(ow, "title_re", None)):
            continue                              # opener 应在带标题窗口（编辑器）里
        w = s.target.window
        in_popup = not (getattr(w, "title", None) or getattr(w, "title_re", None))
        if not in_popup:
            if not s.target.raw_coord or not opener.screenshot:
                continue
            if any(steps[j].action != "window_activate" for j in range(pi + 1, i)):
                # opener 与本击之间夹了输入/按键：显示值变化归因于它们，不是
                # 本击——真实事故：币种聚焦点击 + 键入'riyuan ' 之后的 单位设置
                # opener 被记上 option_value='日元'，千元/日元 全挤进币种
                continue
            dx = abs(s.target.raw_coord[0] - opener.target.raw_coord[0])
            dy = s.target.raw_coord[1] - opener.target.raw_coord[1]
            if not (12 < dy <= 280 and dx <= 170):
                continue                          # 不在 opener 正下方：不像下拉项
        after = next((n for n in steps[i + 1:]
                      if n.screenshot and n.target and n.target.window
                      and n.target.window.class_name == ow.class_name), None)
        if after is None:
            continue                              # 之后没有编辑器截图（回车关窗等）
        try:
            val = _display_value_at(rec_dir / after.screenshot,
                                    opener.target.raw_coord, ocr_items_fn)
        except Exception:
            continue
        if not val or not is_option_like_text(val) or is_weak_anchor_text(val):
            continue
        if not in_popup:
            # 同窗下拉必须验证「显示值变了」；弹层拾取免验（重选同值也合法）
            try:
                old = _display_value_at(rec_dir / opener.screenshot,
                                        opener.target.raw_coord, ocr_items_fn)
            except Exception:
                continue
            if not old or old == val:
                continue
        s.option_value = val
        print(f"  [{s.index}] 选值回读: {val!r}"
              f"（{after.screenshot} 里 opener 位置的显示值）")


def _display_value_at(shot_path: Path, xy, ocr_items_fn) -> Optional[str]:
    """截图里 (x,y) 所在行、其左侧组合框显示区的文本（图标/箭头噪声字符剥除）。"""
    import os
    import tempfile

    from PIL import Image
    x, y = int(xy[0]), int(xy[1])
    l, t = max(0, x - 190), max(0, y - 16)
    with Image.open(shot_path) as img:
        w, h = img.size
        crop = img.crop((l, t, min(w, x + 40), min(h, y + 16)))
        fd, path = tempfile.mkstemp(prefix="rpa_val_", suffix=".png")
        os.close(fd)
        crop.save(path)
    try:
        items = ocr_items_fn(path)
    finally:
        try:
            os.remove(path)
        except Exception:
            pass
    cx, cy = x - l, y - t
    row = [i for i in items if i.bbox[1] - 2 <= cy <= i.bbox[3] + 2]
    if not row:
        return None
    best = min(row, key=lambda i: max(i.bbox[0] - cx, 0.0, cx - i.bbox[2]))
    return re.sub(r"[^0-9A-Za-z一-鿿./:\-]", "", best.text) or None


def _is_list_member(items, it) -> bool:
    """被点中的文字是否为「纵向对齐列」的一员：≥2 个其他文本行与它左边缘对齐
    (±8px)、行高相近、纵向堆叠且相邻不隔太远——下拉列表/菜单/单选列/表格列的
    共同长相。组合框显示值（横向排布）与确定/取消（横向成对）不具备。
    列成员本身还得像选项/稳定文本：面板底部「字段标签+行情条+新闻条」也左对齐
    堆叠（真实误判案例"输入代码"），但行情/新闻行过不了文本判定。"""
    from rpa.runtime.ocr_anchor import is_option_like_text, is_stable_anchor_text
    x1, y1, x2, y2 = it.bbox
    h = max(y2 - y1, 8.0)
    n = 0
    for o in items:
        if o is it:
            continue
        ox1, oy1, ox2, oy2 = o.bbox
        if abs(ox1 - x1) > 8:
            continue                              # 左边缘不对齐
        if not 0.5 * h <= (oy2 - oy1) <= 2.0 * h:
            continue                              # 行高差太多
        if oy1 < y2 and oy2 > y1:
            continue                              # 纵向重叠 = 同一行，不算
        if min(abs(oy1 - y2), abs(y1 - oy2)) > 3.5 * h:
            continue                              # 隔太远，不像同一列表
        if not (is_option_like_text(o.text) or is_stable_anchor_text(o.text)):
            continue                              # 行情数字/新闻行不算选项邻居
        n += 1
    return n >= 2


def _refine_template(step, rec_dir: Path, item, click_xy) -> None:
    """用 OCR 文本行 bbox 从锚点图裁出贴合的模板，替换盲截小块。失败静默保留原模板。"""
    try:
        from PIL import Image
        x1, y1, x2, y2 = [int(v) for v in item.bbox]
        with Image.open(rec_dir / step.anchor_shot) as anchor:
            w, h = anchor.size
            l, t = max(0, x1 - _PAD), max(0, y1 - _PAD)
            r, b = min(w, x2 + _PAD), min(h, y2 + _PAD)
            if r - l < 8 or b - t < 8:
                return
            crop = anchor.crop((l, t, r, b))
            name = step.control_shot or f"tpl_{step.index:02d}.png"
            crop.save(rec_dir / name)
        px, py = click_xy
        tcx, tcy = (l + r) // 2, (t + b) // 2
        for loc in step.target.locators:
            if loc.kind == "image":
                loc.template = name
                loc.offset = [int(px - tcx), int(py - tcy)]
        step.control_shot = name
    except Exception:
        pass
