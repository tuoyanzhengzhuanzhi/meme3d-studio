# meme3d Studio

**把照片 / 表情包做成立体多彩的 3D 打印冰箱贴、钥匙扣、挂件。**

本地运行的像素浮雕工作台 + Agent Skill：上传图片 → 调色/去背 → 可拖动挂耳/磁铁槽 → 导出 Bambu Studio / OrcaSlicer 可用的真多色 3MF、单色 STL、坐标配色 PNG 和项目 JSON。全部在本机 CPU 上完成，图片不上传。

> **共同作者 / Co-authors:** [tuoyanzhengzhuanzhi](https://github.com/tuoyanzhengzhuanzhi)（产品设计、3D 打印领域、测试与真机验证）与 **DeepSeek（AI 共同作者）**（协同设计、代码实现、调试、文档、打包与发布）。两边贡献大致各占一半；详见 [AUTHORS.md](AUTHORS.md)。

<p align="center">
  <img src="assets/demo_input.png" width="250" alt="demo input" />
  &nbsp; → &nbsp;
  <img src="assets/demo_pattern.png" width="420" alt="meme3d pattern output" />
</p>

（demo 图为本仓库脚本生成的原创示例，非用户图片。）

## 能做什么

- **真多色 3MF 工程**：Bambu Studio / OrcaSlicer 打开即带耗材颜色、每部件挤出机、打印机型与工艺预设；本机装有 Bambu Studio 时实时读取全部机型与耗材预设（A1 / A1 mini / P1S / X1C / H2D / P3C / H3C / X2D…），无预设环境自动退回通用设置。
- **两种 3D 分支**：
  - `stepped` 带高度差浮雕（每色抬高 `color_delta_mm`）
  - `smooth` 平滑平面多色 · 高分辨率（自动 cell 再 ÷ `smooth_refine` ×1–×4）
- **细节增强 ×1–×4**：按倍率同时放大网格数与实物尺寸；0.4 喷嘴 ×2 ≈ 0.2 喷嘴同等细节、实物 2×（例：55mm → 110mm）。
- **完整编辑工作台**：Canvas 画笔/橡皮/中键连通填色、撤销、原图叠加、网格、岛屿 保留/桥接/丢弃、调色板颜色与耗材种类、禁用槽位、透明底片、恢复默认、用户预设参数槽（服务端 JSON 持久化）。
- **挂耳**：上/下/左/右、沿边位置、圆角矩形/圆形、宽/外伸/圆角/重叠、圆孔/无孔、孔径；可拖 T 手柄。
- **磁铁槽**：1–12 颗、圆/矩形/圆角、每颗独立形状/尺寸/厚度、位置可拖 M 手柄；槽底/槽顶高度可选（底部 > 0 为真正的内部空腔）；平面间隙 + 厚度余量 + 每颗独立；**冷缩率**按底片耗材自动查表（PLA 0.3%、PETG 0.4%、ABS 0.7%、ASA 0.6%…）或手动覆盖；槽顶自动按层高向上取整、顶部剩余壁厚检查。
- **层高**：0.04–0.24 mm（0.04 为实验性）+ 首层层高；写入 3MF 的 `project_settings.config`（字符串 + `different_settings_to_system` 覆盖项），只改模型层高不改切片器线宽。
- **打印暂停**：磁铁槽封顶层起点前暂停（即封顶前最后一层打印完后），不同槽顶高度自动分成多个暂停、相同槽顶合并；写 `Metadata/custom_gcode_per_layer.xml`（PausePrint，`machine_pause_gcode`，默认 M400 U1）。
- **提示条**：AMS 官方上限（A1/A1 mini≈4 色、H3C≈9 色）超限时提醒 Bambu Studio 可能报 “3MF 文件配置无效” 并乱色，建议 OrcaSlicer / 官方支持该色数的机型；磁铁暂停提示（top_z / 实际暂停时刻 z）；cell 小于喷嘴线宽时也提示。
- **批量导入队列**：多选 ≤40 张图逐张计算，等待/完成 toast，队列点选载入编辑；队列 ZIP 导出（含 `batch_summary.txt` / `batch_config.json`）。
- **3D 预览**：真 WebGL 网格，按住拖动 360° 任意方向旋转（可翻到底面，补了底面面片）、滚轮缩放、双击重置；不是外部模型，也不是切片结果。
- **混色实验：抖动叠色（Floyd–Steinberg）**：用现有耗材颜色在相邻格之间混排，近似更多中间色（无需额外耗材/改线宽，适合渐变和照片；与透明叠层 HueForge 不同，受喷嘴线宽影响，请切片预览）。
- **项目 JSON 载入**：恢复手改 labels、调色板、耗材种类、透明底和全部参数；不重新抠图量化。
- **旧 CLI 保留**：`meme3d.py` 仍可批量生成简单网格浮雕（不写 Bambu 元数据）。

## 快速开始（Windows / 任意系统）

要求：**Python 3.10+**。Windows 建议安装 Bambu Studio 以使用实时机型/耗材预设（不装也能跑，用通用后备）。

```powershell
git clone https://github.com/tuoyanzhengzhuanzhi/meme3d-studio.git
cd meme3d-studio
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

浏览器打开 **http://127.0.0.1:8000**（`app.py` 也会自动尝试打开；如已有服务在跑，直接复用即可，`/api/health` 返回 `{"ok": true}`）。

macOS / Linux：`.venv/bin/python -m pip install -r requirements.txt && .venv/bin/python app.py`（Bambu Studio preset 目录可用环境变量 `BAMBU_PROFILES_DIR` 指定；没有预设也能用）。

依赖：`pillow numpy fastapi uvicorn[standard] python-multipart bambu3mf lib3mf`。`bambu3mf` + `lib3mf` 用于写完整 Bambu 工程元数据；缺它们会退回通用 3MF。

## Windows 免安装 exe（M4）

Release 页面提供 pyinstaller 单文件构建的 **`meme3d-studio.exe`**（Windows x64，约 30 MB）：双击运行会在 `http://127.0.0.1:8000` 启动并自动开浏览器；关闭黑色控制台窗口即停止。无需 Python / venv；本机 Bambu Studio 预设仍会被自动读取（没有则用后备设置）。

- 如果 8000 端口被占用，可在命令行设置 `set MEME3D_PORT=8010` 后运行 exe。
- 未签名的个人项目 exe 可能触发 Windows SmartScreen，选择「更多信息 → 仍要运行」；源码与 `tools/build_exe.ps1` 均在仓库内，可自行核对/重打包。
- 自动化环境可设 `MEME3D_NO_BROWSER=1` 阻止自动打开浏览器。
- `presets_user.json` 会写在 exe 解包的临时目录中，exe 退出后不保留；长期使用建议用 Python/工作台方式，或改存项目 JSON。

## 作为 Agent Skill 使用（skills.sh 布局）

仓库里的 **[skills/meme3d-studio/SKILL.md](skills/meme3d-studio/SKILL.md)** 是自包含技能包（含 `scripts/` 工作台源码）：

```bash
npx skills add tuoyanzhengzhuanzhi/meme3d-studio
```

- 公开仓库包含 `skills/<name>/SKILL.md`，符合 skills.sh 的自动收录布局。
- 其他 Agent：把 `skills/meme3d-studio/` 复制到你的技能目录（例如 DSH 的 `~/.dsh/skills`、项目 `.agents/skills` 或 `.dsh/skills`），然后让 Agent “用 meme3d Studio 把这张图做成 55mm 彩色钥匙扣”。

## 作为 DSH 插件 / 加入 DSH 插件市场

仓库自带一个 DeepSeek Harness **bundle**（`packages/dsh-meme3d-studio/`）：安装后把 `meme3d-studio` 技能注册进 DSH 技能目录（Host 插件只注入 skill，不增加侧边栏 webview）。

- **用索引 Discover**：`Plugins → Discover → Add index source`，添加
  `https://raw.githubusercontent.com/tuoyanzhengzhuanzhi/meme3d-studio/main/market/index.json`
  （若 raw GitHub 访问不稳，可改用 `https://cdn.jsdelivr.net/gh/tuoyanzhengzhuanzhi/meme3d-studio@main/market/index.json`）
  然后搜索 **meme3d Studio** 安装即可。
- **直接装 Git 子目录**（DSH 0.3+）：
  `dsh plugin add git+https://github.com/tuoyanzhengzhuanzhi/meme3d-studio.git#main&path:/packages/dsh-meme3d-studio`
  （不同 DSH 版本的插件 CLI 参数可能略有差异；Discover 索引是推荐方式。）
- 索引文件：[market/index.json](market/index.json)，格式为 DSH plugin market index format 1，仅列出本仓库的 bundle；没有官方市场依赖，也不需要 npm 发布。

## 文档

- [docs/STUDIO.md](docs/STUDIO.md) — 完整中文使用说明 + v0.1 → v0.3.5 功能与修复记录（参数解释、常见警告、打印暂停语义、AMS 限制、层高写入、冷缩/装配余量等）。
- [DESIGN.md](DESIGN.md) — 早期设计草案（M1–M4 里程碑、技术选型；部分为历史内容）。
- [skills/meme3d-studio/SKILL.md](skills/meme3d-studio/SKILL.md) — Agent 技能说明（快速开始、Python API 示例、参数清单、踩坑）。
- [docs/M4_MODULAR_DESIGN.md](docs/M4_MODULAR_DESIGN.md) — **可拆背板 / 立牌一体 / LED 底座**的机械设计草案（磁吸 vs 榫卯、尺寸链、装配间隙、验证顺序；尚未生成几何）。

## 已知限制（请先读）

- **线宽 > 网格**：0.4 喷嘴默认线宽约 0.45mm（顶面 0.40），0.2 喷嘴约 0.22mm。把 `cell_mm` 降到线宽以下只是几何更细，细色块可能被切片器合并/丢失；高分辨率不等于线宽变细。务必切片预览确认。
- **Bambu Studio AMS 限制**：超官方上限可能 “3MF 文件配置无效”并近似换色；OrcaSlicer 对相同 3MF 的颜色/顺序正常（H3C 9 色已验证）。非官方/扩容 AMS 建议 OrcaSlicer。
- **打印暂停**按固定层高/首层高计算；真正的自适应/可变层高由切片器生成，需要手动核对；导出的 3MF 已强制 `adaptive_layer_height=0`。
- 大网格（如 0.2 喷嘴 + smooth ×2 + 细节增强 ×2 + 55mm 钥匙扣 = 733×733 图 / 845×845 布局）本机实测约 37s、3MF 17.5MB、总产物 64MB；上限 80万/120万格，超过仍会拦截。N97 这类低功耗机请耐心等待。
- 本工具不提供打印机安全/切片正确性的最终保证；磁铁装配、冷缩率、层高、暂停点、AMS 映射请按你的机器与耗材试印确认。
- 项目不是 Bambu Lab / OrcaSlicer / DeepSeek 官方产品，也不包含/再分发它们的预设文件（仅读取本机已安装的 Bambu Studio profiles）。

## 开发 / 测试

源码即根目录 `app.py` + `studio_core.py` + `meme3d.py` + `static/index.html`。`skills/meme3d-studio/scripts/` 是同一套源码的镜像副本（为独立技能安装准备；改完根目录可同步复制）。`tools/build_demo.py` 生成 README 的原创 demo 图。测试脚本/历史归档不随公开仓库发布。

## License

[MIT](LICENSE) © 2026 tuoyanzhengzhuanzhi and DeepSeek (AI co-author)

Built with Python / FastAPI / Pillow / NumPy; 3MF metadata via `bambu3mf` + `lib3mf`. Not affiliated with Bambu Lab, OrcaSlicer, or DeepSeek.
