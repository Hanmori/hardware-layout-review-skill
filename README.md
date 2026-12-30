# Hardware Layout Review · PCB 布局与评审 Skill

让 Codex 配合 **Cadence Allegro PCB Editor** 或 **嘉立创 EDA 专业版**，从原理图、网表和器件约束出发，按功能模块规划布局，检查关键焊盘之间的距离，并在编辑器回读后复核实际变更。没有安装 EDA 软件时，也可以用仓库里的样例离线生成布局计划。

**布局占 70%，布线占 30%。** 这是设计与验收的工作权重。布局完成后，Codex 必须展示结果并停止，等用户明确认可当前版本后才能开始布线。只做评审时可直接读取已有设计。

[快速开始](#快速开始) · [工作流程](#工作流程) · [布局算法](#布局算法) · [目录结构](#目录结构) · [工程接入](#工程接入)

## 快速开始

### 安装到 Codex

需要 Git 和 Python 3.10 或更高版本。离线脚本仅使用 Python 标准库。在 PowerShell 中执行以下命令，将仓库克隆到个人 Skill 目录。

```powershell
git clone https://github.com/Hanmori/hardware-layout-review-skill.git "$HOME/.codex/skills/hardware-layout-review"
Set-Location "$HOME/.codex/skills/hardware-layout-review"
```

如果目标目录已有本地副本，先核对本地修改与远端地址。已从本仓库克隆的副本可在目录内运行 `git pull --ff-only` 更新。重新打开 Codex 会话后，可直接使用以下提示词。

**布局任务**

> 使用 $hardware-layout-review 对当前 PCB 进行模块化布局。优先检查电源模块、去耦电容和反馈电阻。列出尚未确认的大电流路径，完成布局后展示各模块放大图和关键引脚距离，等待我确认。

**只读评审**

> 使用 $hardware-layout-review 评审这块板的回流路径、跨分割、高速接口、散热和可制造性。按严重度给出位号、网络、证据和复核方法，不修改工程。

### 跑通离线示例

在仓库根目录执行，输出保存在本地 `plan.json`。无需打开编辑器。

```sh
python scripts/layout.py assets/demo/board.json assets/demo/job.json -o plan.json
```

[示例板](assets/demo/board.json) 上的 U1 已锁定，R1、R2 初始位置离各自服务的引脚较远。[任务配置](assets/demo/job.json) 要求两颗电阻纵向排列，分别靠近 U1.1 和 U1.2，焊盘中心距离上限为 1.5 mm。

| 检查项 | 示例结果 |
| --- | --- |
| 候选动作 | 移动 R1、R2，U1 保持原位 |
| 两个目标焊盘到对应引脚的距离 | 各约 1.30 mm |
| 计分网络的预计总长度 | 约 28.90 mm → 2.60 mm |
| 生成走线 / 未解决项 | 0 / 0 |

在 `plan.json` 中查看 `moves`、`placementMetrics`、`netCoverage` 和 `estimatedLengthMm`。示例有 6 个焊盘，其中 4 个参与线长估算，另外两个所属网络各只有一个端点。终端显示的混合优化前后长度从离散重排后开始计算，因此可能同时为 2.60 mm。

首次规划仍有移动待执行，`layoutId` 为空。示例仅演示规划，不能把示例数据发送到真实工程。

## 工作流程

```mermaid
flowchart TD
    A[核对工程版本、网表、封装和机械约束] --> B[划分功能模块并确认电流与铜区]
    B --> C[解析式全局布局]
    C --> D[离散重排、贴脚、对齐与间距检查]
    D --> E[模拟退火与拥塞估算]
    E --> F[检查候选并在工程副本执行净变更]
    F --> G[回读坐标、焊盘、DRC 和未连网络]
    G --> H{布局稳定且复核通过？}
    H -->|仍可改善| C
    H -->|存在阻断| I[停止写入并报告原因]
    H -->|通过| J[展示布局和版本标识，停止等待]
    J -->|用户要求修改| B
    J -->|用户明确确认该版本| K[按授权布线、铺铜和逐层复核]
    K --> L[输出差异和评审报告]
```

- **先分模块**。每个电源 IC 与输入输出电容、电感、反馈和补偿器件组成独立模块。沿电流、信号方向安排模块，减少交叉和折返。缺少连续电流、峰值电流、去回流路径或铺铜范围时先向用户核实。
- **先贴脚，再对齐**。以对应焊盘中心计算距离。优先缩短最远的一件，再缩短合计距离，随后比较行列对齐、净距和非地连线。关键位置被占用时允许移动未锁定的挡路件。
- **每批回读**。核对目标位置、旋转方向、引脚、实际间距和网表。一次任务最多执行三批实际写入，遇到重复姿态、回读异常或预算耗尽时停止并说明原因。
- **先确认再布线**。确认前禁止试布线、生成布线命令、打孔或铺铜。布局或相关约束变更后，旧确认失效。确认后按授权处理各电气铜层，电源层先铺电源，余下合规区域铺对应地铜，逐层验证实际连通性。

## 布局算法

| 阶段 | 方法 | 解决的问题 |
| --- | --- | --- |
| 解析式全局布局 | 按焊盘偏移、网络中心和关键引脚建立加权平方距离目标，结合边界投影和重叠排斥 | 为可动核心和外围找到跨越原位置的候选坐标 |
| 离散重排 | 比较原布局、正反顺序、紧约束优先和解析目标，检查允许角度与实际包络 | 给关键阻容腾位，保证器件能合法放回 |
| 模拟退火 | 尝试平移、旋转、换位及整组移动，降温时保留历史较优解 | 允许合法的暂时退步，探索局部微调难以到达的方案 |
| 布线反馈优化 | 用 RUDY 估算非地网络的布线需求，结合通道容量、障碍和已有热点评分 | 识别飞线短但扇出拥挤的区域 |

默认允许重排时启用混合搜索。解析迭代上限为 40 轮，退火尝试 240 次，默认种子为 42。可在任务的 `optimization` 字段调整预算和拥塞权重，详见[配置及输出说明](references/layout-eda-workflow.md#混合优化配置与结果)。

GND 和已确认的其他地网不参与普通线长及拥塞评分，仍须检查回流。拥塞模型只估算单层等效容量，已有热点需提供同坐标系的区域、严重度与来源。候选结果无法保证全局最优或实际多层可布性。

### 去耦、供电与短支路

布局时按功能脚划分去耦服务区。可指定局部回流焊盘，并在具备装配和几何依据时评估固定芯片背面的器件位置。供电检查覆盖支路、铜颈和有效过孔。确认布线后，低速双端网优先选择等长路径中转折较少的方案，输出长度、转折数和绕行比。

详见[局部回流与背面投影](references/layout-eda-workflow.md#局部回流与背面投影)、[供电路径检查](references/layout-power.md#从支路核对供电)和[阻容扇出](references/layout-placement.md#按实际扇出选择阻容位置)。

## 目录结构

```text
hardware-layout-review-skill/
├── SKILL.md                    Codex 入口、任务分流和确认规则
├── README.md                   安装、示例和工作流程
├── scripts/
│   ├── layout.py               布局规划入口与受限的低速路由
│   ├── copper.py               铺铜、孤铜清理、边缘地孔和 GND 兜底计划
│   ├── analytical.py           解析式全局布局
│   ├── placement_search.py     模拟退火与多轮微调
│   ├── congestion.py           拥塞估算与热点反馈
│   ├── emit_batch.py           生成编辑器批次命令
│   ├── allegro.il              Allegro SKILL 适配脚本
│   ├── easyeda.js              嘉立创 EDA 专业版适配脚本
│   ├── review_batch.py         核对计划和回读快照
│   └── build_review_report.py  从差异记录生成评审报告
├── references/                 布局、布线、电源、高速、DFM 与报告规范
├── rules/
│   └── ti-platforms.json       TI 平台相关规则
└── assets/
    ├── demo/                   离线板级快照和任务配置
    ├── docs/                   参考资料
    ├── examples/               电源、晶振、网口和 DDR 布局示例
    ├── templates/              多层板参考图
    └── index.json              资料索引与适用范围
```

## 工程接入

| 环境 | 需要准备 | 支持范围 |
| --- | --- | --- |
| 离线规划 | 毫米制板级快照、任务 JSON、已核实的约束 | 生成计划、检查回读数据、整理差异报告 |
| Cadence Allegro | 已打开的工程副本、Cadence MCP 桥接、[allegro.il](scripts/allegro.il) | 识别实例、读取器件、预览批次、执行与回读 |
| 嘉立创 EDA 专业版 | 可用的本机 API 网关、目标窗口与工程标识、[easyeda.js](scripts/easyeda.js) | 检查目标文档、读取快照、执行与回读 |

真实工程需另外配置对应的编辑器和桥接服务。先备份工程，在副本上核实层名、单位、底面旋转方向、禁布区和已有铜。两个编辑器共用规划器，`emit_batch.py` 只生成命令，具体执行步骤见 [EDA 工作流](references/layout-eda-workflow.md)。

内置 A* 路由器仅处理未布的顶层低速双端网络。多层布线、差分调长、电源铜区和其他复杂约束需结合编辑器原生能力处理。完成后用编辑器重新取数，检查 DRC、未连网络及实际铜面。

### 铺铜与地网

布局确认后运行 `scripts/copper.py` 生成铺铜计划。默认铜到走线、焊盘和器件的退让为 **10 mil**，默认沿板边按约 **100 mil** 间距生成 GND 缝合孔候选，并删除回读中确认的孤铜。普通 GND 默认依靠铺铜连接。只有铺铜后重新读取仍存在 GND 飞线时，才传入 `--copper-readback` 生成 GND 兜底走线。没有回读数据时，计划会停止并标记 `readbackRequired`。

```sh
python scripts/copper.py snapshot.json job.json --approval approval.json -o copper.json
python scripts/copper.py snapshot.json job.json --approval approval.json --copper-readback after-pour.json -o copper-after-readback.json
```

`copper.layers` 必须列出实际电气铜层，`copper.powerLayers` 列出需要先保留电源区的层，`copper.groundNets` 列出已核实的地网。默认值不替代当前工程的板厂、安规、阻抗和叠层规则。

### 评审与交付

将实际回读快照保存为 `after.json`，与写入前的计划配对使用。

```sh
python scripts/review_batch.py plan.json after.json -o findings.csv
python scripts/build_review_report.py findings.csv -o review.md --scope "本次改板差异"
```

若差异检查报错，先核实输入与每项异常，停止后续写入。差异为零仅说明所跟踪的对象符合计划。整板放行还需核对制造规则、信号完整性、回流、散热和测试条件。

### 进一步阅读

- [Skill 执行规则](SKILL.md) · [模块化布局](references/layout-placement.md) · [约束与证据](references/layout-constraints.md)
- [电源与铜区](references/layout-power.md) · [高速接口](references/layout-highspeed.md) · [布线与逐层铺铜](references/layout-routing.md)
- [DFM 与测试检查表](references/dfm-test-checklist.md) · [常见失效案例](references/failure-cases.md) · [评审报告模板](references/report-template.md)
