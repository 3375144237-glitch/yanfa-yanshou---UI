# UI 实现、修复与验收 Skill

适用于 Web/H5、iOS、Android、鸿蒙及跨端页面。目标是让差异被发现并留在台账，让“已修复”有源码和运行对照依据。工具不能保证 AI 的视觉判断必然正确，也不能只凭一份 Skill 阻止拥有文件写权限的调用方绕过流程。

## 安装

在本工具仓库执行：

```bash
python3 scripts/install_ui_skill.py --project "/研发Git仓库的绝对路径"
# 更新已有安装，保留旧版备份和项目日志
python3 scripts/install_ui_skill.py --project "/研发Git仓库的绝对路径" --upgrade
```

安装两份 Skill、执行契约、schema v4 模板与自包含工具。保留项目 AGENTS 受管区块以外的规则；旧版副本按哈希备份。项目内工具需要 Python 3.9+、Pillow 11.3.0、openpyxl 3.1.5；使用项目隔离环境安装，不修改前端运行依赖或把这些工具打包到产品。

- 实现/修复：[ui-implementation](.agents/skills/ui-implementation/SKILL.md)
- 只读验收：[ui-acceptance](.agents/skills/ui-acceptance/SKILL.md)
- 数据和完整命令：[执行契约](.agents/skills/ui-implementation/references/workflow.md)

schema v1–v3 不迁移为通过。重建范围，复用原始设计、图片与源码快照；旧结论需重新对照。

## 实际执行

先读项目问题日志和对应 Figma 评论，建立设计节点、页面状态、模块及公共组件实例依赖。已有页面在改动前留存真实源码和运行基线。新页面可直接实现首版；不能冒称相对不存在的“无 Skill 基线”提升。

`run_ui.py` 提供六类操作：prepare 默认未验收并重置失效证据；snapshot 固定源码；compare 生成同尺寸双图、像素候选和源码绑定；record 保存实际逐项对照并自动登记差异；repair 请求闭环复验；report 统一生成双表。项目辅助脚本可以采集原始数据，不能独立决定最终通过或生成替代报告。

节点结论由九类检查计算。缺少设计/实际/并排证据、明确方法或必要检查，不能判一致；未知项阻止模块和页面完成。旧差异即使本轮写成一致，也会继续保留，直到有真实产品源码变更、同条件逐项吻合和基线回归。局部改善但整页变差，仍不计已修复。像素误差仅作回归防护，不是通用还原率。

多个页面通过 page_id 分区，共享组件维护 component_id 和所有 instance_id。修改公共组件后，所有受影响实例证据失效；未修改模块在相同条件且依赖哈希一致时可以复用。不会为了验证每个实例重复实现同一个组件，但最终每个页面状态都要检查。依赖关系需真实完整，工具不能自行证明漏报的依赖不存在。

## 交付与完成状态

report 生成：

- `reports/issues.xlsx`：单张“验收记录”表，六列“设备、截图、问题描述、优先级、验收状态、备注”。遗留差异为待修复，未完成闭环的问题为待确认，截图嵌入设计与实际局部并排图。
- `reports/已修复问题记录.xlsx`：六列“位置、修复前、修复后、问题描述、修复状态、备注”，只放有完整闭环的项目。前图为实际运行局部，后图为设计与最终运行对照；待确认不进入此表。
- `reports/assessment.json`：全部节点覆盖、未验收范围、页面/模块/组件状态、历史问题及修复结果。
- `reports/manifest.json`：工具、输入、结果和工作簿指纹；后续改动需要重新出表。

零项明确写0，并嵌入可用对照样例；无运行图时明确未采集，不能编造。设计属性不可读、字体实际命中不可观测、目标端不可用时保持未验收。缺少 FIGMA_TOKEN 时可用项目已有 MCP 读取设计与评论，不能默默跳过设计检查仍宣布完成。

```bash
python3 .agents/skills/ui-implementation/tools/check_run.py --checklist outputs/本轮/run.json --stage final
```

退出0表示已声明范围证据完整且无遗留；1表示遗留/待确认；2表示结构、证据或报告错误；3表示未验收。部分结果可出表，但不能冒称全部通过。要约束绕行，把该命令接入项目受保护 CI，并审查范围清单及依赖变更；仅发送仓库链接不会自动安装、执行或建立CI约束。

## 可选采集工具与开发验证

既有 `scripts/yanfa_review.py` 继续支持 Figma REST/MCP统一快照、Web和已有Appium会话的属性采集。其报告是机器属性候选，不能替代 v4 最终交付入口。浏览器证据不能冒充原生设备；鸿蒙需要已验证外部驱动或统一快照。接入见[快照规范](docs/接入与快照规范.md)、[Web示例](examples/web-review.json)和[原生示例](examples/native-review.json)。Figma令牌只从环境读取，不写入仓库。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm ci
# 缺少浏览器时安装；本机已有Chrome可用 --channel chrome
npm run browser:install
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python scripts/smoke_web.py --channel chrome --out .cache/smoke-新编号
.venv/bin/python scripts/smoke_skill.py --channel chrome --out .cache/skill-smoke-新编号
python3 scripts/check_docs.py
node --check scripts/capture-web.mjs
git diff --check
```

测试包括默认未验收、遗漏差异、缺源码变更、基线恶化、台账漏记、报告替换、多个页面状态及公共组件依赖失效，使用合成数据。真实设备、真实设计读取和复杂视觉判断仍由目标项目实测。

## 回滚

重构前稳定点为 tag `pre-ui-skill-refactor-20261211` 和分支 `backup/pre-ui-skill-refactor`，均保留提交 `b271dbb`。需要回退时从此 tag 创建恢复分支，审核后同步；不要覆盖该 tag、强推或删除备份。项目中已安装的副本也需要从选定版本重新执行安装器 `--upgrade`。
