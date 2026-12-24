# Windows-MCP 协作与跨窗口操作

启动服务时设置以下环境变量。当前运行的旧进程需要重启后才能加载变更。

| 变量 | 建议值 | 用途 |
|---|---|---|
| WINDOWS_MCP_POINTER | virtual | 通过 UIA 操作前台可见控件，保留系统鼠标位置 |
| WINDOWS_MCP_PROGRESS | 1 | 操控时在顶部提示框显示详细进度。虚拟指针仍由独立进程绘制 |
| WINDOWS_MCP_CAPTURE_POINTER | 已停用 | 虚拟指针只在桌面显示，任何值均不能将其加入截图 |
| WINDOWS_MCP_CONTROL | true | 启用控制协调。启动倒计时由个人配置单独设置 |
| WINDOWS_MCP_COOPERATIVE | 1 | 操控期间只按实体 Esc 退出。移动鼠标只影响空闲计时，点击、滚轮和其他实体按键在后续步骤前触发等待。 |

同窗口点击、滚轮或按键释放后，连续 3 秒没有新的点击、滚轮或按键才继续。移动鼠标不会延长同窗口的等待。同一次干预的输入等待和失焦恢复共用 15 秒。核对原窗口、用户输入和权限并成功恢复后，下一次独立干预才获得新的 15 秒。超时停止剩余操作，符合条件时才最小化。正常移动鼠标不会中断批次。协作模式禁用鼠标距离和组合键退出，实体 Esc 急停，不重放操作。

中间批传 return_to_client=false，末批默认尝试返回原客户端。正常兜底要求最后一次写操作结束后满 8 秒且键鼠空闲 3 秒，两段时间可重叠。独立 Wait 和 WaitFor 轮询间隔不再推迟返回，真正读取窗口时仍保护前台。批内 wait 属于当前事务，在批次结束前不会切走。新的写操作取消旧计时，用户切到其他窗口也取消正常兜底。WINDOWS_MCP_RETURN_AFTER 可设为 1–120 秒，设 0 关闭兜底。FIFO 默认排队上限仍为 45 秒。

用 ControlStatus 核对 enabled、cooperative 均为 true，pointer_mode 为 virtual。任务结束调用 ControlStatus(release=true)。接管或实体 Esc 后停止，禁止重放。

## r10 操作和诊断

### Excel 粘贴

- 默认逐格回读。临时网格文本会尽量加上 [Windows 剪贴板排除标记](https://learn.microsoft.com/en-us/windows/win32/dataxchg/clipboard-formats)，避免进入系统剪贴板历史和云同步。它不阻止第三方程序读取当前剪贴板，不改动原快照或系统设置。先核对窗口、工作表、单元格和原值。若在派发前遇到短暂剪贴板读锁，松开 Ctrl 再复核。只在确认从未发送 V 且剪贴板序号、原值和用户输入未变化时继续。一旦派发，不再重试快捷键。
- 公式原文优先取自单元格。若 Excel 只提供公式标记，插件只对当前活动起点核对同一窗口可见公式栏，成功时回执包含 `formula_exact` 和 `bar`。多格粘贴不会借用其他格的原文。公式栏隐藏、编辑器拥有焦点或原文不同都不能通过严格核验。需要核算结果时同时提供 `expected_results`。
- 若图表和网格同时存在，写入前检查选区和原值，写入后再次获取当前网格。只有同一进程的临时前台变化允许在核验期限内只读观察，默认 1.5 秒，仅识别到同一 Excel 进程的非模态 Net UI Tool Window 时可延至总计 2.5 秒。指定 verify_timeout 时不会延长。重新取得前台后必须重新取证。
- `EXCEL_PASTE_REJECTED` 表示已识别 Excel 的明确拒绝。`EXCEL_PASTE_PROMPT` 表示区域大小不符，需要人工判断。两者均保留弹窗，携带 `DISPATCHED_ONCE`。收到这些标记或未确认回执时先检查窗口，不要重新派发。

### 协作和回执

- 同窗口的移动不触发接管。切窗后先等足 3 秒共享输入静默。若能确认剩余活动仅为鼠标移动，且指针已静止至少 350 毫秒，可以恢复已核验的原窗口。持续移动、按住按键、身份不符或事件来源不明均不能走这条恢复路径。正常 8 秒自动返回仍须满足系统空闲条件。
- `ControlStatus(details=true)` 可查看最近输入类型的时间、等待原因、尝试激活时点和激活耗时。没有记录具体键值、坐标和单元格内容。精简状态在累计统计与本次任务统计相同且没有异常时标明 `metrics_match_task=true`，完整数字可从 `task.metrics` 读取。释放时始终提供完整累计诊断。与 r9 一样，单任务中未出现且累计为零的部分事件不重复列出。
- 精简 Batch 保留核验等级和失败位置。至少五条同类等距成功回执可合并成编号范围，如 `#1-10` 或 `#2-38/4`（从 2 到 38，间隔 4）。显式指定 `hwnd:` 的切换在确认前台后缩短默认停顿，指定的 `wait_after` 仍然生效。
- 窗口树、相同帧和视觉结果仅在同一有效会话复用。独立的 stdio 服务生命周期、HTTP 会话和不明身份不会共享缓存。精简模式不更改截图范围、清晰度或模型观察结果。虚拟指针使用独立轻量进程，协作模式不会为它额外加载进度面板依赖。

### 独立实机复测

使用独立测试桌面并保持其他窗口空闲。运行 `tests/manual_excel_r9.py --stress` 检查 100 次双格粘贴，`--strict-series` 对照公式原文和计算结果。无参数时覆盖多格、负例和 6 张图表。均只使用独立的临时工作簿。运行 `tests/manual_alt_tab_r10.py --installed` 前先取得用户配合，留出空闲时间，跟随 A、B 窗口提示。此项仅等待实体输入，实体 Esc 后停止。其他实机入口可使用 TEST_BUILD 指定待验版本。

## r9 保留功能


- 协作模式默认采用方案 A，WINDOWS_MCP_WAIT_MODE=intervention。用户切窗后，已满足的 3 秒安静时间计入同一次焦点恢复。轮询、持续输入、按住不放、恢复失败都不会刷新 15 秒。设置 WINDOWS_MCP_WAIT_MODE=batch 可恢复 r8 的整批累计预算。仅明确指定的 switch 或 ensure_window 可在验证本进程快捷键的松开事件后省去重复等待，自动返回仍核验真实空闲。
- 绑定唯一窗口并用 expected_sheet、expected_cell 和 expected_before 指定粘贴起点。选区超出写入区域时先定位单个起点。派发前验证剪贴板和原值，派发后仅回读。DISPATCHED_ONCE 表示可能已写入，先检查结果，禁止重放。verified=grid:N,linked 表示已在同一原生网格中从目标表的已选中单元格完成回读。真实图表焦点仍需用 exit_chart。formula_presence 只代表公式标记和结果变化，原文核验须用 strict_formulas=true。
- 资源管理器内先按 Ctrl+Shift+N 或 F2，再用 {"op":"rename_item","rename_from":"新建文件夹","text":"经营数据"}。只接受同一窗口的单选编辑框，先核对原名和新文本，再提交一次并验证选中项。重名冲突或确认弹窗会停止操作。
- 顶部只有一个进度提示，虚拟指针随 DPI 调整，单击和双击有独立波纹，闲置 1.5 秒淡出。只允许完整软件窗口截图。WindowState 显式设置 diff=true 并请求附图时，30 秒内同一会话、同一窗口、位置和像素均不变才省图。diff=false 强制全量。Screenshot 和保存原图不受影响。
- 虚拟模式默认精简回执，WINDOWS_MCP_COMPACT=0 关闭。Batch(details=true) 返回每步信息，ControlStatus(details=true) 返回完整计数和最近 64 个事件，默认显示最近 3 个事件。guard_stops、dispatched_unconfirmed、confirmed_rejections、faults 分列保护拦截、已发未确认、明确拒绝和故障。issues 包含预期的保护测试。
- request_utf8_bytes 统计参数紧凑 JSON，response_utf8_bytes 统计文本内容，查询本身的响应从下一次可见。text_tokens_estimate 按两者字节和除以 3 向上取整估算，不含工具目录、协议、图片和推理。image_bytes 统计实际图片字节。vision_total_tokens 只记录服务商明确报告的用量。
- 视觉仍需用户授权外发。仅显式传入目标句柄、精确标题和问题才分析完整软件窗口。默认对小字、表格和图表保留高精度，WINDOWS_MCP_VISION_DETAIL=high 可强制高精度。相同目标、原始像素、问题及配置的结果仅在进程内短暂复用。WINDOWS_MCP_VISION_CACHE_SECONDS 默认 8，范围 0–30，设 0 禁用。令牌和图像不写入日志或仓库。

## r7 协作计时与核验

- 运行中的协作请求通过有效检查点更新进度。30 秒无进度仍触发卡死保护。取消、主动释放、代次失效和实体 Esc 不允许续期。连续运行 30 秒本身不会中断 Batch。
- 批内显式等待期间检测到新的按键、滚轮或点击会进入本次中断的 15 秒预算。松开后安静 3 秒恢复。超时停止余下步骤，控制权仍可显式释放。超时和物理退出分开记录。鼠标移动距离与组合键均不作为退出条件。
- ControlStatus(start_task=true) 开始一个进程内统计区间，包含这次调用。task 给出区间编号、经过毫秒数及计数差值。metrics 保留服务累计计数，issue_* 是异常分类。timing.events 的 requested_ms 是返回请求相对计时起点的时间，elapsed_ms 是确认前台或失败的时间，delay_ms 是超过目标的毫秒数。blocked_by 记录空闲或读取阻塞，lease_expirations 记录无进度超时。系统拒绝切换时仅提示，不注入激活按键。中间批继续传 return_to_client=false。
- Excel 粘贴建议传 expected_sheet 和 expected_cell。可以加 expected_before 指定起点原值（字符串），expected_results 按行展开为每格显示值字符串，null 代表该格不追加结果检查。示例为 {"op":"paste","text":"3\t=A1*2","expected_cell":"A1","expected_sheet":"Sheet1","expected_before":"","expected_results":["3","6"]}。strict_formulas=true 要求 UIA 提供并精确匹配公式原文。若 Excel 仅暴露公式标志，严格模式可能在写入后中止，须先检查现场，禁止重放。回执区分 formula_exact 和 formula_presence。
- 顶部提示始终从截图中排除。截图传入 expected_sheet 时会在截图前短暂重查，截图后再次核对。出现错页、无法确认的弹窗、网格原值变化或完整窗口绘制失败时停止。旧步骤不会自行重发。

## r8 Excel 窗口和输入保护

- `WindowState(excel_name="报表.xlsx")` 按带扩展名的文件名列出可见与最小化的同名候选。旧窗口保留。另存为时拦截同一进程内其他窗口的同名文件，资源管理器双击可识别扩展名的工作簿时也会预检。这些检查不能证明保存目录和文件身份，仍需核对完整路径和覆盖提示。
- 同名文件需独立打开时，在已核实的运行对话框中明确输入 `excel /x "完整路径"`，同一个绑定窗口的 Batch 最后两步可用 `[["enter"],{"op":"await_excel","name":"报表.xlsx","timeout":8}]`。末步只等待新进程的唯一前台窗口，不负责启动程序。用户输入变化、窗口有歧义或超时均会停止，下一批按回执中的 hwnd 绑定并复核。
- 工作表改名使用 `{"op":"rename_sheet","expected_sheet":"Sheet1","name":"销售明细"}`，确认原表、功能区、标签编辑框和改名后的同一单元格。功能区快捷键若无法确认 Alt 生效，停止后续字符。Ctrl+G 和 F5 只允许从已核实的 Excel 网格打开定位。
- 粘贴后重新获取当前网格，核对工作表、起点、行列、值及公式证据。回读失败只重查，不自动重复粘贴。切表或重绘期间拒绝不完整的整窗画面，允许有限次刷新。Batch、Screenshot 和 Snapshot 的 save_path 均保存原分辨率 PNG，回传图的压缩与尺寸限制独立生效。
- 独立实机验证脚本 `tests/manual_excel_r6.py` 可设置 TEST_TIMER=1 测长批次和空闲返回。运行前需确认 ChatGPT 在前台，测试仅操作新开的空白 Excel，退出时保留已有恢复记录。

### Excel 图表验收

选择图表后可用 `{"op":"exit_chart","name":"图表 1","expected_sheet":"经营看板"}` 回到网格。name 使用已核对的对象名，与图表标题分开。已在目标网格时不发按键。只有当前焦点为同一窗口的指定图表时才发一次 Esc。若 Excel 仅暴露活动工作表窗格，核实后可发送一次 Ctrl+Home，再核对目标工作表。编辑框、其他对象、同批发生用户接管等情况停止。

Batch 完成数只确认已派发步骤。插入图表后传入 state_query="图表" 并核对“图表设计”选项卡已选中，再展开添加数据标签的菜单。选中图表时，图表旁的浮动按钮可能持续重绘。需要验收工作表时，先在已确认的原窗口退出图表选择并返回网格，再用 expected_sheet、wait_settled 和 screenshot_after 检查整窗画面。WINDOW_BUSY 表示尚未拿到稳定帧，请只重查状态，勿再次插入图表。参考 tests/manual_excel_r6.py 的 TEST_CHART_PATH 可选测试。测试使用中文 Excel 和新的独立实例，不保存工作簿。

## 可选视觉识别

双击安装目录的 Setup-Vision.cmd，或运行 custom/setup-vision.ps1。选择 1 使用魔搭，主模型 Qwen/Qwen3.8-Flash-Next，备用 Qwen/Qwen4-35B-A3B。可改选智谱、百炼、本地 Ollama 或用户指定的 OpenAI 兼容地址。仅本地环回地址允许 HTTP。输入密钥时不回显，留空沿用同一地址的现有凭据。设置程序发送一张合成色块验证服务，成功后才保存。选择 0 关闭，凭据可在 Windows 凭据管理器内删除。

所有使用此安装和同一 Windows 用户配置的客户端共享 %USERPROFILE%\.windows-mcp\vision.toml。该文件只含开关、接口和模型参数。密钥单独保存在 Windows 凭据管理器，按接口隔离。不要把个人配置加入项目或导出包。ControlStatus.vision 和 WindowState 会显示 [Vision=ON]。更换现有配置可直接重读，首次安装新代码需要重启 MCP 服务。

普通截图、Batch 和 WindowState 不自动联网。只有明确获得发送窗口内容的授权后，才可在 Screenshot 传入 window="hwnd:编号"、vision_title="完整窗口标题" 和 vision_query="要核对的内容"。这会把指定软件完整窗口的等比例 JPEG 及问题发给所选服务，返回纯文本观察、模型、耗时、图片尺寸及窗口边界，不保存文件。不能与局部截图、网格线、标注或 save_path 混用。勿发送含敏感信息的窗口。视觉输出只作观察，必须另行核对控件身份和遮挡后才可点击。

主模型限流、服务繁忙、网络失败或空响应时在同一服务最多尝试一次备用模型。认证失败、证书错误、取消和窗口不符时不切换。服务可能计费或限流，取决于账号和所选模型。普通本地自动化不依赖视觉配置。

## 连续操作和回读

- 表格粘贴使用 `paste` 并设 `loc=null`。可以用 `expected_sheet` 和 `expected_cell` 核对工作表和起点。普通文本和数字对照 UIA 值逐格读取，按制表符和换行拆分，单批上限 1024 格。目标需可读，格式化或舍入使读数不一致时请检查现场。公式原文可用时精确比较。仅有公式状态时，回执中的 `formula_presence` 表示核对了公式标记及相对写入前的变化，无法证明表达式完全相同。已存在且结果没有变化的公式可能被保守拦截。
- `verify_timeout` 默认 1.5 秒，控制两轮读取之间是否继续等待。支持的编辑框按替换或插入结果检查。未通过核验时会停止剩余操作，即使指定了 `stop_on_error=false`。不会自动重发 Ctrl+V，也不会接着按 Enter。仅在支持读回时使用默认模式。特殊自绘输入框可显式指定 `require_verified=false`，无法读取时会标注 `PASTE_UNVERIFIED`。Excel、含制表符的粘贴及自动提交始终要求读回。
- 对窗口内异步切换可用 `await_focus`，支持 `class_name`、`name`、`automation_id`、`control_type` 的精确匹配。它只观察焦点。菜单从 Alt 起合在同一批，归属不明或用户插入操作时停止。焦点恢复后出现 `CONTEXT_LOST` 应先观察当前选区。最近自动返回的客户端仍在前台时，继续输入要显式绑定原任务窗口。
- Batch 的 `expected_sheet` 参数用于后置截图，需先让指定工作表的可见单元格获得焦点。截取前后均检查工作表。位于文件信息页、弹窗或错误的表时返回 `VIEW_MISMATCH`，不保存图像。普通完整窗口截图仍可用于诊断。对于颜色、加粗、边框、侧栏以及图表位置，用完整窗口图核对。插入图表前后先检查选择窗格，不要盲目重复插入。
- `notice.panel` 提供顶部面板布局、缩放和紧凑模式。新增 `paste_verified`、`paste_unverified`、`paste_rejected`、`clipboard_restore_skipped`、`menu_steps`、`context_stops` 和 `auto_returns` 计数。显式释放会取消尚未执行的返回。
- `tests/manual_excel_r6.py` 在独立中文 Excel 实例中验证三次分批粘贴、错误起点、菜单、插入选项卡、定位、缩放、另存为返回和工作表截图。测试只关闭自己创建的空白工作簿。运行 `tests/manual_navigation_speed.py` 可对比共享安装与源码环境的方向键耗时。部署后两者为同一版本。

## 顶部提示框和启动倒计时

协作模式将状态、执行步骤、客户端、队列、等待时间和 Esc 退出提示合并在顶部中央的同一个窗口内。静默期间保留退出提示，释放后隐藏。提示框不激活窗口，允许鼠标穿透，且继续排除在 MCP 截图之外。依据前台窗口所在显示器的工作区与有效 DPI 重新布局。小尺寸工作区采用紧凑版，切换显示器、分辨率或缩放比例时自动调整。

要在个人电脑上取消开始操控前的倒计时，可在 `%USERPROFILE%\.windows-mcp\config.toml` 的现有 `[control]` 段内设置以下选项。已有此段时仅修改该字段。默认读取该文件的本机服务都会采用此设置；显式指定独立配置的客户端以各自配置为准。

```toml
[control]
consent_countdown_seconds = 0
```

设置为 0 后，符合控制条件的操作可以直接开始。改回 10 可以恢复十秒倒计时。保持控制协调开启，重启服务后查看 ControlStatus 的 consent_countdown_seconds 和 notice.layout。正常显示时 notice.visible 为 1，释放后为 0。

青色箭头表示当前定位点，橙色环表示控件调用返回成功。需通过窗口状态核对业务效果。键盘操作不会产生指针点击。指针约 2.4 秒后自动隐藏。UIA 不支持的控件仍会报错，不自动切换到实体鼠标。

## Batch 示例

先在唯一的 Excel 窗口绑定 window。以下为按键打开定位框并返回的示意，完整标题以现场 WindowState 为准。

```json
[
  {"op":"shortcut","shortcut":"ctrl+g"},
  {"op":"await_window","name":"定位","timeout":3},
  {"op":"shortcut","shortcut":"esc"},
  {"op":"await_window","name":"工作簿1 - Excel","timeout":3}
]
```

await_window 仅等待同进程、同权限、精确标题且稳定的前台窗口。支持标题变化和对话框往返。其他应用须使用 switch 或 ensure_window。显式 expect_window 继续约束后续步骤。未预期弹窗、目标不唯一、权限变化或超时应重新观察，不能盲目重放。

### r4 窗口恢复

- 关闭对话框后用 `{"op":"await_parent","timeout":3}` 等待已记录的直接所有者回到前台。适用于另存为后标题尚未知或有重名文件的情况。插件检查原弹窗已经不可见、所有者句柄、进程、创建时间和权限，并连续确认窗口稳定。无直接所有者时仍须显式指定目标。
- 同一批先绑定主窗口，再进入它的对话框，最后只剩等待、状态或截图时，如果对话框已关闭，会自动核对原主窗口并返回 `[PARENT]`。显式 expect_window 不启用这项自动跟随。继续发送输入前请显式使用 await_parent 或 await_window。
- 虚拟模式的 switch 和 ensure_window 按唯一句柄切换，支持恢复最小化窗口。只在空闲且身份匹配时尝试激活，与本次中断共用 15 秒等待预算。未获确认时不派发下一步输入，不重放已经执行过的步骤。
- Batch 可以传入 `state_query` 和 `state_max_nodes`，直接取得符合名称筛选条件的控件编号和 rev。传入查询时返回完整匹配项，普通 return_state 仍返回增量。图表动画时可用 `screenshot_after=true, wait_settled=true` 比较完整窗口连续渲染的画面，Excel 画面持续剧烈变化时会拒绝输出。仅截图时不再为判断画面稳定重复遍历 UIA 树。
- 资源管理器详细信息视图优先匹配原列表项。中心点未命中时仅检查同一行内的候选点，要求一致的 UIA RuntimeId、名称、类型、前台窗口和无遮挡检查。双击只调用一次默认操作。

## 完整窗口截图

Screenshot、Snapshot 的图像模式、WindowState 的附图和 Batch 的后置截图必须传入 window，例如 "hwnd:12345" 或唯一窗口标题。不能使用 region 或 display 截图。遇到同名窗口先读 WindowState 返回的候选句柄，再按 HWND 绑定。切换对话框后应指定该对话框。截图只绘制一个顶层窗口，不包含其他弹窗、进度提示、虚拟指针或桌面。未绑定、被最小化、窗口变化、黑帧或绘制失败时不输出截图。OCR 读取完整窗口，只对识别结果做区域过滤。

ControlStatus 的 build 为 coop-3.15.8-r10，capture_policy 为 explicit_full_window_only。notice.visible 表示提示条实际可见的窗口数量。timing 中的 takeover_idle_seconds 为用户退出操控后的空闲门槛，与 auto_return_seconds 分开。events 仅保留最近 64 项计时记录，不保存输入文字。

metrics 是本服务进程内的累计值，重启清零。基准测试可取前后两次差值。calls 按 MCP 入口计数，包含本次 ControlStatus、前置拒绝和执行失败。status_calls 是其中的状态查询次数。batches 和 images 统计 Batch 调用和实际返回图片数。issues 包含异常、保护拦截、批次暂停或中止等，需用回执区分预期测试。tool_ms 为包装器内的累积耗时，未包含对话等待和控制状态查询。resumes、timeouts、restores、parent_returns 分别统计等待恢复、等待预算耗尽、最小化恢复和已确认的父窗口返回。virtual_clicks、virtual_double_clicks 统计虚拟指针调用成功次数，业务效果仍须核验。计数器不保存输入内容或图像。

Batch 接受操作对象数组，也支持 [["ctrl+home", "right"]] 形式的快捷键组。点击列表项时 clicks=2 仅调用一次经复核的 UIA 默认动作。缺少默认动作或稳定标识时会停止。

## 验证

运行 `python -m pytest tests/test_coop_banner.py` 验证布局、文字边界、窗口切换和队列繁忙时的显示。实机测试 `python tests/manual_window_policy.py --installed` 会检查顶栏唯一、居中、无焦点抢占和鼠标穿透样式，并记录首次 Batch 用时。

在项目虚拟环境中运行 python -m pytest tests/test_cooperative_windows.py tests/test_focus_recovery.py tests/test_window_capture_policy.py。交互桌面运行 python tests/manual_window_policy.py --installed 可用当前配置新启独立测试进程，用临时窗口测试重名、虚拟点击、窗口遮挡和截图限制。运行 python tests/manual_shared_timing.py 可检查 3、15、8 秒计时。测试期间应保持桌面空闲。

运行 `python -m pytest tests/test_batch_recovery_r4.py` 检查窗口身份变化、遮挡和画面稳定。运行 `python tests/manual_explorer_details.py` 使用临时目录验证当前安装的资源管理器详细信息视图双击。

运行 `python tests/manual_excel_dialog.py` 在中文 Excel 中打开独立空白工作簿，验证 F12、另存为、取消、返回原窗口、控件查询和完整窗口截图。该测试不保存工作簿，只在确认测试进程及窗口身份后关闭它。它不覆盖实际写入文件后的异步改名。
