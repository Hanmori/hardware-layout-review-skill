# EDA 工作流

脚本路径相对本 Skill 根，数据保存在项目工作目录，使用 Python 3.10+ 标准库。每次执行记录输入版本、候选、编辑器回读、DRC 与未连网络差异。只在副本上执行目标批次，单独审查每次写入。没有编辑器时可运行离线部分。

## 数据与范围

`assets/demo/board.json` 和 `assets/demo/job.json` 是虚构的离线输入，不能用于真实编辑器。按同一结构构建实际输入。

- board 为编辑器返回的设计标识，revision 是当前版本，unit 为 mm。xy、start、end 使用同一绝对板坐标。parts 必须有唯一 ref、side、locked、xy、pads，每个 pad 含字符串 pin、net、绝对中心 xy。保存 rotation、封装和 ID。lines 仅自动收集顶层铜线段，进行底面布局前必须把底层已有铜、禁布和连接分别补入 blocked 和 existingNets，缺资料禁止写板，vias 用外径 diameter。drc 与 unconnected 为独立的稳定记录数组，未知时省略，不能填空数组冒充通过。
- job 的 board 与 revision 必须相同。boundary 是完全落在可用区的保守矩形，blocked 覆盖槽孔、切角、区域限制、固定铜、弧线、独立焊盘、过孔周围限制和其他未建模障碍。格式统一为 [xmin,ymin,xmax,ymax]。existingNets 列出所有层已连接铜、过孔、覆铜及不可移动网络。禁止省略未建模铜。若共用 GND 使尚未接铜的器件也受限，按焊盘回读实际接触。只有确认所有相关地脚均未接铜时，才在 devices 对应位号下填写 unattachedGroundPins（字符串脚号列表）与 contactEvidence（回读依据）。仍须保留已有铜障碍，禁止解除物理连接或锁定。
- envelopes 按位号给相对封装原点的矩形，含实际角度下的完整器件、焊盘及装配约束。padBoxes 按 位号.脚号 给相对焊盘中心的矩形，至少覆盖端点器件的所有其他焊盘。端点所在器件本体允许布线，局部禁布必须额外填入 blocked。核实端点是顶层可接焊盘。gap 取适用规则中足够的保守净距，分别考虑铜边、器件间距和走线间距。坐标公差留裕量。几何、网络分类、区域和间距均经核对后才允许 geometryVerified 为 true。
- 只接受分阶段配置，旧版 place 和 route 合批已禁用。stage 先为 placement，route 必须为空。modules 按核心芯片列 core、kind（电源填 power）、area 绝对矩形、members（包含核心，所有位号唯一归组）、rows。每排用 axis（x 横排或 y 纵列）、align 对齐基准（center 居中、min 或 max 对齐同侧边）、region 首个器件原点搜索矩形、items 按功能脚顺序指定 ref、pin、anchor 和由手册或工程确认的 maxMm。anchor 为同模块核心或前排器件的同网焊盘。阻容含固定件均须纳入 rows。每排按实际包络自动计算紧凑节距，旧 pitch 不再控制排布。默认取已核实的 gap 作为最小装配净距，若工艺要求更大则用 minGapMm，避免重复计入包络已含的余量。每个独立阻容也用单件行表达。按实际功能分组，不能把整板塞入同一个虚构模块。
- 按真实顶底面标注 TOP 或 BOTTOM。所有有焊盘的器件进入旋转评估，包括模块核心及未入排成员。devices 按位号给约束，例如 `{"J1":{"fixed":true},"U1":{"allowedRotations":[0,180]}}`。每个 item 也可限制角度，设备级优先，允许列表必须含当前方向。先核实极性、插拔和固定方向，不能交换网络。rotationSign 与 bottomRotationSign 分别指定顶、底面原生正 90° 在导出坐标中由 (x,y) 变为 (-y,x) 时为 1，变为 (y,-x) 时为 -1。未校准只比较原向和 180°。非正交、锁定、无几何依据和已布铜相关对象保留原位。旋转后完整核对焊盘、原点及机械干涉。
- GND 精确名称忽略大小写，其他已核实铺地网名列在 groundNets 中，按名称精确匹配，严禁跨域并网。地网不进入普通线长或交叉代价，另核查高频回流和连通性。阻容 anchor 应指向实际对应的非地 IC 焊盘，特殊终端需在 anchorReason 写明依据。按 placementMetrics 对照每件的 pin、anchor、beforeMm、distanceMm 和 limitMm，检查贴脚效果。行列有为贴脚而增加的间隔时记录 pinAlignmentShiftMm，按 targetGap 验收。
- flows 仅指定需关注交叉与方向的同网端点段，例如 `[{"from":"U7.3","to":"L1.1","direction":[1,0]}]`。方向可选。flowBefore/flowAfter 是这些段的交叉数、反向数、投影长度，未录入时为 null。线长评分自动扫描输入快照全部非地网络，独立于 flows。双端用直线与 45° 组合，3 至 16 端用同距离度量的最小生成树，更多端用半周长估计。每网只计一次，覆盖表 netCoverage 含各网端点数、模型、未命名和单端焊盘。不得将估算值当实际线长。平面网单独检查回流。对照设计核实未计分项，缺失真实连接时先修复数据。
- maxPasses 默认 8，允许 2 至 40。search.history 记录每轮变动行数及估算线长。无可行解时先检查归组、封装原点、朝向、搜索网格与模块通道，在合法范围内自主重试，不得削减安全间距或放宽硬约束。达到上限未收敛的计划不得发令。
- power.paths 记录已核实路径，每段含 core、net、segment、returnPath、continuousA、peakA、copper（层别与铜区）、evidence（用户回复或已确认资料）、confirmed。未明确先按 layout-power.md 提问。只有明确不涉及供电的范围可用空路径、notApplicable 为 true 并写 reason。
- 布局模式下的 emit_batch 仅处理器件。每批回读后立即用 review_batch.py 对照计划内 rowChecks 复检，未通过先修正。若发生旋转，使用计划的 readbackConfig 作为回读后的下一份配置，核对其中已转向的 envelopes 与 padBoxes，不能复用旧包络或二次旋转。无旋转沿用当前配置。保持原始快照不变用于审查。用刚读回的实际板重新规划，要求无未解项且无须再移动，从结果取 layoutId。若还需改动，自动继续优化并再验；同次任务最多 3 个实际写入批次，重复姿态或回读异常即停止，保留备份和诊断，不等待用户反复催促。按 SKILL.md 展示结果和标识后必须停下，结束当轮等待用户。禁止提前准备布线任务。
- 收到用户针对该版明确认可后，才记录单独的 approval.json，字段为 approved 布尔值、layoutId、userReply（逐字记录实际答复）。脚本只校验记录与标识，不能验证说话人或理解否定，Codex 必须核实实际上下文，禁止自行补写。新任务重新读取工程，将 stage 改成 routing，保留相同模块与电源数据，route 每项用 class 为 low_speed、net、from、to、width，仅限未布顶层低速双端网。调用 layout.py 与 emit_batch.py 时都要加 --approval approval.json。审批和 --apply 是两回事。变更模块、网表、位置、角度、板版本或供电方案后重新展示并确认。原生路由同样受限。
- 差分、DDR、电源、安规、射频、多点网、推挤、跨层、铺铜及调长不能送入该简化路由器。交由具备适用约束的原生操作完成或列为未完成项。无法证明模型完整时仅提供方案，不能伪造核实标志。

## 局部回流与背面投影

对已确认去耦回路，在 `modules[].rows[].items[]` 内可指定下列字段。示例仅演示格式，数值须由当前工程确认。

```json
{
  "ref": "C8", "pin": "1", "anchor": "U2.4", "maxMm": 1.2,
  "returnPath": {"pin": "2", "anchor": "U2.5", "maxMm": 1.4}
}
```

- `returnPath` 要求电容返回脚和目标芯片的指定地脚同网且已确认地网域。仅为这一对添加投影距离上限，主功能脚贴近程度相同时优先缩短局部回流距离。回读核对 `returnDistanceMm` 与 `returnLimitMm`，平面距离不能代替真实回路。不可凭同网猜测 PGND 和 AGND 的服务关系。此处字段与 `power.paths[].returnPath` 的文字证据用途不同。
- 默认器件投影互斥。只允许已位于不同板面的两件 SMD 在证据充分时投影重合。核心必须设 `devices.U2.fixed` 为 true，行设 `hardRegion` 为 true，给每个获准器件填写 `devices.C8.region` 原点范围，并在该 item 填入非空字符串 `backsideEvidence`，写明核查依据。区域必须适用于所有允许角度，必要时缩小角度集合。
- 先核对双面装配、板厚、底面高度、测试点、通孔、散热焊盘、已有铜和返修空间。将所有禁止区域独立建模为 blocked。脚本仅验证字段和二维关系，不识别三维干涉或焊接工艺。授权只放宽该器件与其固定核心之间的异面投影，不会主动翻面。存在疑问时保留默认限制。

## 混合优化配置与结果

两个编辑器共用 `scripts/layout.py`。在 `stage` 为 `placement` 且允许重排时默认启用三种算法。可省略整个 `optimization` 字段。参数示例使用虚构数据，仅说明格式。

```json
{
  "optimization": {
    "seed": 42,
    "iterations": 40,
    "trials": 240,
    "cells": 10,
    "pitchMm": 0.2,
    "congestionWeight": 1.0,
    "feedback": [
      {"box": [6.1, 5.25, 8.9, 6.75], "severity": 2, "source": "离线示例的既有拥塞报告 A 区"}
    ]
  }
}
```

- `seed` 默认为 42，范围为 0 至 4294967295。保持输入、环境和种子一致以复现实验。`iterations` 为连续求解轮数上限，默认 40，允许 1 至 300。`trials` 为退火提案数，默认 240，允许 1 至 20000。`maxPasses` 分别限制离散搜索和最终微调轮数。预算越大，运行耗时越长，不能据此宣称全局最优。
- `cells` 为每轴拥塞格数，默认 10，允许 2 至 64。`pitchMm` 取代表性的走线中心距，省略时用布局 grid 作粗略代理，不可用作实际工艺规则。`congestionWeight` 为拥塞代价权重，默认 1.0，两者均须为正。单层等效容量无法证明多层可布性，未建模的过孔、换层、铜区和高速约束需另查。
- `feedback` 默认为空，仍自动计算预计拥塞。已有可靠信息时填写与板框同坐标系的毫米矩形、正数严重度及可追溯来源。先核对版本、单位、范围与实际瓶颈，不能凭空填入热点。数值越大越倾向避开该区，硬性限制仍须填入 blocked 或器件区域。脚本不自动读取 EDA 报告。
- 检查计划内 `optimization.enabled` 与禁用原因。`rearrangeExisting: false` 跳过混合搜索，保留原有限域摆放和旋转检查。布线阶段不运行布局优化。`analytical` 记录迭代、二次目标、区域不可行清单、连续解残留接触及改善方案的投影步数 `legalSteps`。连续解接触要以离散后的几何复核为准。`annealing` 记录尝试、合法、接受、接受较高能量及改进次数。`refinement` 记录后续微调。
- `baseline` 是通过约束和排布复核的输入布局，缺失时为 null。`discrete` 为离散重排结果，`before` 是两者中选作优化起点的方案，`afterProjection` 和 `after` 分别为投影后和最终结果。对照 `worstPinMm`、`sumPinMm`、`lengthMm`、`congestionPenalty` 和 `routeCost`。最后一项为估算线长加拥塞代价乘权重。查看 `congestion` 的峰值利用率、溢出量、反馈代价及至多五个热点。只有微小的拥塞收益且其他指标均无改善时，低于 grid 与 pitchMm 较小值的十分之一则保留原布局，避免反复写板。
- `search.discreteConverged` 只表示前置搜索结束。必须按实际回读重算，确认 `search.converged` 为真、无 moves、无 unresolved、拿到当前 layoutId，并独立完成布局验收。更改优化配置、反馈、已有铜网络、线段或过孔后旧确认失效。未经新确认不得转入布线。

## 既有布局重排

默认 `rearrangeExisting: true`。行列的 region 是初始局部搜索提示，默认在模块 area 内按锚点距离扩展。确有工艺或机械限制的行须显式设置 `hardRegion: true`，器件原点硬限制用 devices 对应位号的 region。要求保留周围器件时设 `rearrangeExisting: false` 并固定禁动件。区域、朝向和位号范围始终以用户授权为限。选定范围之外的对象标 fixed，禁止将普通可移动件的旧包络重复加入 blocked。

检查输出 rearrangement 的 attempts、selected 和 displaced，并对照 moves 核实每项净变动。仅实测合法的整批目标可写入。换位时先判断目标占用顺序，先移走挡路件。循环换位若编辑器拒绝重叠中间态，须在副本中用已验证合法的临时空位或原生组操作。不能保证安全执行时保留候选并报告阻断。回读后自动重算直至稳定，实际工程未验证前不得称已换位。

## 规划与批次

```sh
python scripts/layout.py assets/demo/board.json assets/demo/job.json -o plan.json
python scripts/emit_batch.py allegro board.json job.json
python scripts/emit_batch.py easyeda board.json job.json
```

第二、三行仅选实际目标编辑器。此处为布局阶段；布线阶段另按上面的确认规则运行。emit_batch 从原始输入重新规划并打印命令，不连接软件。默认 Allegro 生成回滚预览，嘉立创EDA 生成只读检查。任何规划报错、非零退出或 unresolved 都先排查，不能复用上次输出。要生成实际写入命令，在对应命令追加 `--apply --backup 已核实备份文件`。核实备份是当前设计的可恢复副本并检查内容，脚本只验证文件存在且非空。生成后不得手改坐标或网络，发送前再次确认快照与模型一致。

## Allegro

1. 调 cadence_list_instances(app="allegro")，匹配实例、打开的 .brd、目录与版本。先 allegro_inspect 查看 board、layers、stackup、components、nets、drc。无桥接时不要用坐标点击代替。读取 cadence://docs/allegro-skill-guide。调用 allegro_backup_board 并核实，处理未保存差异。
2. allegro_load_script 加载 scripts/allegro.il，只定义函数。allegro_eval_skill 调 hlrParts()，返回设计名、单位、已放置器件行。依次映射 ref、xy(mm)、rotation、镜像、锁定、焊盘列表（编号、网络、绝对中心）。镜像按 BOTTOM 处理。对照完整网表补查未放置器件。另读取线段、过孔、板框、禁布和约束。所有非 hlrParts 几何用当前设计单位换算。核对顶层实际名称 ETCH/TOP。
3. 对照当前快照和目标，先执行预览并比较回滚前后数据。失败或回滚不确定时停止。只在全量几何未变化、无嵌套事务并已备份的副本执行生成的提交表达式。使用电气 cline，不能用丝印命令。提交后核对实际线段和目标网络；编辑器合并线段时需人工按实际路径复核。
4. 布局阶段仅回读、检查和展示，停止等待确认。布线阶段才重铺受影响形状，刷新完整 DRC 与飞线。确认差异后按任务保存副本，用 allegro_save_board 核实保存状态。错误时回到已核实副本，不覆盖原板。

## 嘉立创EDA专业版

按 easyeda-api 技能检查本机网关 /health、/eda-windows，指定 windowId，读取当前工程和 PCB 的 uuid。通过 /execute 传入 scripts/easyeda.js 全文加换行及下列返回语句（请求体用 JSON 编码，替换实际标识）：

```js
return await layoutBridge({action:"inspect",board:"工程uuid/文档uuid",revision:"当前版本"})
```

将返回的 snapshot 保留字段与顺序，并把同级 drc 加入快照。另采集飞线和未建模几何。API 原单位 mil，脚本已转 mm，用已知焊盘核对绝对坐标。先在另存的工程副本上重新采集。用对应 emit_batch 输出整个代码作为 code 发送到同一窗口。核对 beforeDrc、drc、snapshot 和 saved。网关异常、权限拒绝、API 版本差异、切换窗口或超时即停止并回读，禁止重发写命令。补偿撤销只覆盖已跟踪对象，必要时恢复副本。布局完成后仅检查并展示，停止等待用户确认。布线阶段完成重铺、网络和 DRC 复核再按任务保存并回读。

## 差异评审

```sh
python scripts/review_batch.py plan.json after.json -o findings.csv
python scripts/build_review_report.py findings.csv -o review.md --scope "本次改板差异"
```

重新采集 after.json，检查和输入快照同一坐标、版本和层定义。差异检查非零时检查每项，异常变更不保存。另核实层叠、网表、间距、真实端点接触、铜皮更新、回流及关键约束。无差异只表示跟踪对象匹配，不说明整板通过。正式评审见 report-template.md。

## 全层实铜验收

执行整板布线时必须按 layout-routing.md §10.1 处理每层。Allegro 对照实际 ETCH 层、动态形状状态和网络，嘉立创EDA 对照实际铜层、铺铜区域与重建结果。先核实编辑器能力和备份。已有合规铜面直接验证，缺失的在授权范围内用编辑器原生网络铜面补齐，禁止以无网络图形、画线或地孔代替。重建后按 report-template.md 逐层记录证据。简化脚本仅处理局部走线，不创建铜面，快照差异为零也不能通过此项。无法重铺或无法回读的层明确列为未完成。
