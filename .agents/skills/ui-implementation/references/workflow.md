# 执行契约（schema v4）

从已安装的 templates/run-checklist.json 复制清单到项目本地输出目录。以下路径相对清单目录，源码路径相对 project_root；不将项目数据写回工具仓库。依赖 Python 3.9+、Pillow 11.3.0、openpyxl 3.1.5，在项目隔离环境安装。

## 范围与数据

- design：Figma链接、版本、单位和全部节点。node_snapshot 指向保存的真实读取结果，含 figma_url、page、node_count、nodes；inventory 与其逐ID、可见性、边界、布局、导出设置一致，另加 rendering 映射。Comment、Annotation、Measurement 各自记录 read/empty/unavailable/not_applicable；不可用写原因和影响。
- inventory 节点字段：id、parent_id、name、kind、visibility_status、visible、bbox、design_status、layout、layout_status、export_status、export_settings、rendering。状态为read时须有实际值；不可读为unavailable并写reason。bbox为x/y/width/height；layout保存实际布局属性。隐藏节点明确visible=false；可见性未知也计范围。
- rendering：code/platform 使用 code_refs（file、locator）；新页面尚未创建的源码可加planned=true，仅design阶段允许缺文件，实现/最终阶段必须存在。asset绑定本节点非空exportSettings及导出清单；covered只用于不可拆分的非文字细节，并关联获准祖先资源；unresolved写缺口；隐藏节点用not_rendered。export_manifest为 {"exports":[]} 或真实导出项，每项含node_id、source_url、property=exportSettings、settings、formats、file及保存节点JSON的evidence。不能用画板截图替代授权素材。
- pages：每项 id、name、node_ids，全部可见/未知可见性节点只分配一次。nodes使用设计的真实全局唯一ID；不同文件ID冲突时先命名空间化并保留来源。
- targets：id、page_id、platform、device、viewport、runtime、data_id、states；states每项id、name。device为IOS/安卓/鸿蒙/PAD/PC。runtime记录实际浏览器/宿主版本、系统、DPR/字体缩放等；viewport是明确尺寸；data_id固定数据版本。条件变更需要新一轮，不能关闭旧条件的问题。
- modules：id、page_id、name、design_node_ids、source_files。每个范围节点只归一个模块，包含实例内部。source_files包含影响该模块的页面源码、样式、tokens、资源和布局依赖；不能把报告或Skill文件当产品变更。
- components：id、source_files、instances；每个实例含id、page_id、module_id、node_ids。全部可见内部节点列入对应实例；公共样式/主题也可作为共享依赖组件。多个页面使用同一源码时必须列齐所有消费页面。
- implementation.reviews与final.reviews：prepare自动建立所有目标状态与节点，缺省检查结果unverified。禁止status、review_complete、node_verdicts等手填完成标志。
- repairs只登记issue_id、before_comparison、baseline_comparison；状态从最终证据计算。annotations按问题ID保留人工priority/note，不允许覆盖计算状态。

所有源码依赖必须真实完整。工具只能检查已声明依赖和渲染映射，无法发现调用方故意隐藏的依赖；对路由、主题、公共容器和资源的变更要审查依赖表。

## 命令与操作

示例命令在研发项目根目录执行。将 <清单> 等替换为本项目真实相对路径；命令中的 id 都来自清单。

```bash
python3 .agents/skills/ui-implementation/tools/check_run.py --checklist <清单> --stage design
python3 .agents/skills/ui-implementation/tools/run_ui.py --checklist <清单> prepare
python3 .agents/skills/ui-implementation/tools/run_ui.py --checklist <清单> snapshot
```

snapshot在修改前保存实际产品文件及哈希，输出source_snapshot路径。prepare对依赖已变的逐项证据重置为未验收，不删除差异历史；依赖未变、条件相同的记录可以保留。默认从当前源码采集证据；只有明确来自历史运行的截图才能绑定其对应历史快照。

采集器负责截图的真实来源。compare输入必须是同条件、同倍率的局部PNG或JPEG；长页用全页与局部两级对照，不能拉伸、错位对齐或裁掉差异。设计与运行图须同尺寸；不知道尺寸映射时保持未验收。

```bash
python3 .agents/skills/ui-implementation/tools/run_ui.py --checklist <清单> compare --target <目标ID> --state <状态ID> --node <节点ID> --design <设计局部图> --actual <运行局部图>
```

命令输出comparisons/.../record.json路径，固定设计图、实际图、并排图、像素候选、运行条件与依赖源码快照。不会根据平均误差自动判matched。候选阈值只是提示，不是精度容差。全页使用 --node @page；改动前加 --page-role baseline，最终加 --page-role final。最终全页存在候选时，实际核对后补 --pixel-explanation <具体说明>；不明则保持未验收，回归恶化不能用说明豁免。每个页面状态分别绑定，原始全页基线不可被后续结果替换。局部原始基线必须绑定该全页基线的同一源码快照。历史图加 --source-snapshot <对应历史快照路径>，不能拿当前图冒充历史图。

实际查看并排图，结合可读运行属性逐节点填写检查JSON。九个键固定为presence、content、geometry、layout、layering、assets、text、interaction、continuity；每项result为matched/different/unverified/not_applicable。后三种需具体reason；different可给priority，缺省待评估。例如单项结构为：

```json
{"geometry":{"result":"different","reason":"该元素实际可见左边缘比设计偏右，详见局部对照","priority":"P1"}}
```

该例只展示一项，不代表其余八项已检查。不要批量把未核对项填matched；不可观测时用unverified。文字需读取实际字体face；精确数值须有读取记录。不同状态、重复元素逐项核对。

```bash
python3 .agents/skills/ui-implementation/tools/run_ui.py --checklist <清单> record --phase implementation --target <目标ID> --state <状态ID> --node <节点ID> --comparison <对照record.json路径> --checks <九项检查JSON>
```

存在像素候选时，只有逐项核对后能解释剩余差异，才加 --pixel-explanation <具体结论>；否则保持未验收。最终版本用 --phase final 重新记录。记录different立即写findings目录及稳定问题ID（目标、状态、节点、检查项），不依赖预先写死的问题列表。该目录禁止放未登记图片；旧记录不可覆盖。报告读取整个目录，防止本轮清单漏掉已有差异。项目其他目录中的任意图片不能自动被识别为问题，发现后必须通过record入账。

```bash
python3 .agents/skills/ui-implementation/tools/check_run.py --checklist <清单> --stage implementation
```

修复真实源码后重新运行，生成受影响节点与最终全页对照，记录final检查。最终matched不能自行关闭历史问题；登记修复请求：

```bash
python3 .agents/skills/ui-implementation/tools/run_ui.py --checklist <清单> repair --issue <问题ID> --baseline <原始局部基线record.json>
python3 .agents/skills/ui-implementation/tools/run_ui.py --checklist <清单> report
python3 .agents/skills/ui-implementation/tools/check_run.py --checklist <清单> --stage final
```

只有真实源码变化、修复前/原始基线/最终运行的设计和条件一致、最终全部逐项吻合，且局部与全页像素误差不比原始基线差，才进入已修复表。相对修复前也不得恶化。无法量化的改动不能宣称通过该回归检查；保留待确认及缺口。已有原始页面是基线；没有无Skill版本时不冒称它是无Skill对照。

report即使有遗留/未验收也生成真实双表。issues.xlsx只列遗留差异/待确认；已修复问题记录.xlsx只列已完成；未验收范围写结论与assessment.json。两表嵌局部证据；零项显示0及可用对照样例，没图就明确未采集。manifest绑定工具、输入、结果与工作簿，手改表格后必须回到annotations更新再生成，不能绕过统一出表。

## 门禁和边界

design通过才进入产品修改；implementation校验当前实现逐项记录；final保留实现阶段完整记录并核对最终源码与正式双表，不能跳过实现阶段对照。设计说明不可读时，即使视觉看似吻合也保留未验收。退出0为已声明范围无遗留且证据完整，1为遗留/待确认，2为数据/证据错误，3为未验收。未通过时可交付部分报告并继续未阻塞范围，不能宣称全部完成。

多页不用重复实现共享组件；依赖变动会使所有受影响实例失效，单页或单模块改动不使无关节点失效。受影响实例或页面复验缺项时，共享组件相关修复不得进入已修复表。机器报告保留前后源码哈希变化与受影响实例ID。最终全页对照仍需逐状态采集，以发现接缝、布局传导和遮挡。依赖不完整、未观测字体/宿主或动态状态不能借缓存算通过。

工具能防止已知误用，不能证明人工判断真实，也不能阻止有写权限的调用方篡改工具或伪造截图。生产项目应将final命令接入受保护CI，并审查清单范围、依赖和工具版本。单独发仓库链接或堆叠更多规则无法保证执行。
