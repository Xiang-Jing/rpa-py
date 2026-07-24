"""适配层：特定界面形态的操作知识，与通用定位/动作原语分离。

判定标准——什么算「适配」：代码里写死了**某种具体界面的布局不变量或文案**
（"参数编辑器"标题、组标签在最左列、单选圆钮字符……），换一个应用就没有意义。
反例（不算适配，留在通用层）：文本稳定性启发式、对话框按钮归一、窗口边缘锚定
——机制通用，只是参数按本项目的目标应用调过。

当前适配：
- param_editor：Wind「参数编辑器」弹窗（对话框圈定/组标签几何/逐行改值 edit_row）。
  回放端 Bot.edit_row 与录制端 enrich 行标签提取共用同一套布局不变量。

有意**留在原地**的适配点（角色通用、多处引用，搬动收益小）：
- ocr_anchor._TIME_PAT/_QUOTE_PAT 及 is_stable/weak/option_like_text：
  行情终端动态数字的长相调参，但「锚点文本稳定性判定」本身是通用机制；
- ocrutil.dialog_button_text/is_dialog_button_row：确定/取消 OCR 变体归一，
  中文对话框通用约定；
- generator/normalize._OVERLAY_WINDOW_CLASSES（TfrmShader 遮罩）：Wind 特定
  窗口类的录制去噪；
- generator/structure.py + emit_structured.py：「指标块」工作流识别与结构化
  生成——生成器一侧的适配，已自成模块；
- config.OCR_URL 缺省值：Wind 内网 OCR 服务地址。

新增一种界面形态的适配时：新建模块、入口函数收 bot 实例（复用其定位链/
点击/快照原语），Bot 上只加一个薄委托方法（生成脚本的调用契约）。
"""
