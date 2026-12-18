# 在现有 Ubuntu 看板上启用自动更新

安装一次后，服务器约每三分钟主动从公开仓库检查 `main`。只接收当前提交在 GitHub Actions 的 `Dashboard release checks` 中通过的 **push** 结果。PR 检查、手动运行、旧版本成功、正在运行或取消的任务均不能触发发布。

无需在 GitHub 保存服务器密钥、安装自托管 Runner、开放新端口或建立私网。服务器必须能直接通过 HTTPS 访问 `github.com` 和 `api.github.com`。发布器不接受远程命令，不提供 SSH 会话。

首次升级内部身份和会话保护须按[主机配套升级](SECURITY_UPGRADE.md)联合切换。禁止将依赖新凭据的网关作为独立页面更新直接下发。

## 日常推送

在最新 `origin/main` 上开发，提交前完成适用测试和差异审阅。仓库公开，发布前不提前上传代码。明确获准发布后，在干净的短期分支使用已登录的 Git 和 GitHub CLI 执行一次命令。

```bash
python3 -B -m deploy.ci.publish
```

默认命令核实远端地址、主线基线、本地提交和发布范围，读取待推提交的 Git 树，拒绝受管目录中不会下发的资源、缺失的启动文件、超限文件、缺漏或模式错误的认证模板及无效表单。纯文档、独立 API 和测试仍可正常提交。随后普通快进推送到 `main`。遇到分叉或分支规则拒绝会停止，禁止强推。重复执行相同提交只核对回执。首分钟每两秒查询一次 GitHub，之后降低频率。命令中的计时只包含 GitHub 阶段。

**主线回执仅确认版本。** GitHub 对每次 `main` 推送核实仓库、分支、非强推标志和当前提交，成功后服务器可自动拉取。手工直接推到 `main` 也会触发更新。请限制仓库写入及工作流修改权限，开发期间先完成回归。需要远程全量回归时，在发布命令后加 `--pr`，或手动运行工作流。PR 会完整执行脚本语法检查、看板和 Chromium 回归、独立 API 测试、Flutter 分析与测试、合成 Web 联调。合入主线后只确认版本。选用 `--pr` 时，回执还须明确列出本次 PR 编号与相同的主线基线 SHA。GitHub 暂未提供这份关联时，合并会停止，核对后可重新执行原命令。

中断后用 `python3 -B -m deploy.ci.publish --watch-main <完整主线提交号>` 恢复跟踪。关闭跟踪不会中止服务器更新。核实上线结果请查看发布日志或公开页面的实际版本。

日常改版直接编辑 [登录与邀请注册模板](../deploy/pages/login.html) 和 [团队模板](../deploy/pages/team.html)，与工作台走同一个发布命令。`deploy/pages/` 只接受这两份普通 HTML 文件。`deploy/login/` 保留旧版初始模板与认证程序。该目录、依赖或主机配置有改动时仍需单独安排配套升级。

## 已安装主机的一次性提速

在已经启用 `pdd-release.timer` 和认证页扩展的腾讯云看板主机上操作。确认正在运行的版本和安装文件来源。在审阅过的项目根目录中执行一次升级，或者在开发机用 `python3 -B -m deploy.fast.command` 生成等效的单次终端粘贴命令。生成的命令自带发布器文件和校验摘要，不需要 GitHub 令牌、服务器密码或上传业务文件。

```bash
sudo /usr/bin/python3 -I -B deploy/fast/install.py
```

安装器暂时停止原发布定时器，等待当前发布结束，在原发布锁内备份两套下载器到 `/var/lib/pdd-release-control/before-fast-release`，遇到未知改动停止。安装后自动恢复定时器，并用两个独立的非特权账号预热缓存。安装不会停止看板或同步服务。服务器发布器与线上应用分开更新，单独推送代码无法替代这一步。

- 独立服务每约 12 秒通过 HTTPS 只读查询公开 Git 仓库的主线引用，启动时只记基线。引用变化约 5 秒后，固定文件变更唤醒原发布服务，约 12 秒后再提醒一次，避免 GitHub 回执还未就绪。通知不携带代码或命令，不开放端口，不使用 GitHub REST 额度。网络故障会延迟重试。为给原流程留出匿名 API 配额，每小时最多主动提醒四个版本，其余变化仍由三分钟定时器处理。
- 主程序和登录模板分别使用 `/var/cache/pdd-release-app` 和 `/var/cache/pdd-release-pages` 的独立 Git 对象缓存。每套缓存至多保留两份各 32 MiB 的对象包。`registered.pack` 保存上次登记的提交和文件树，`snapshot.pack` 保存候选版本。业务忙碌、页面检查失败或回退后重试仍可使用原基线。每次重新核实 Git 提交、快进关系和手工升级文件差异。缺少有效缓存或版本跨度较大时按原流程拉取。服务器仍依据已确认的主线版本执行发布，业务锁、备份、健康检查和回退保持不变。
- 正常小改动以一分钟为目标。GitHub 排队、网络延迟、首次下载、备份大小、业务忙碌或回退都可能延长耗时。对照 GitHub 推送时间、服务成功日志及登记版本测量，不能以通知时间作为上线时间。
- 查看通知状态可运行 `systemctl status pdd-release-watch.service pdd-release-watch.path`。停用原定时器会同步停止快速通知。只需要撤销本次提速时，在相同目录运行 `sudo /usr/bin/python3 -I -B deploy/fast/install.py --detach`，或用生成命令时的 `--detach` 版本。原件恢复后保留同机备份和对象缓存。本版允许先单独撤销页面扩展再撤销 fast。撤销 fast 仍会检查两份下载器、原件和现存配置，不能手工删除发布程序目录。新装主机若两份下载器已等于本次审阅文件，也会保留其原件，再安装监听和缓存配置。

## 现有主机升级受信发布器

日常推送只更新受管应用和页面。新业务代码可兼容没有维护锁的旧主机。在受信控制器升级前，旧主机仍沿用原有停机、恢复与下载逻辑。维护锁需要控制器和业务写入口都已更新才生效，首次切换选择没有同步、绑定和写入的时段。已安装 fast 的主机无需先撤销 fast。

以下是管理员的一次性操作。在完整、已审阅的仓库目录中使用系统 Python。脚本按固定路径及摘要核对原件，支持已接入 `e0b7f5a` 认证页面扩展的主机，兼容原版 worker、首次发布修补版 worker（Git 对象 `0dea3c3`）以及原版、首次修补版和 `4986fa6` fast 下载器。遇到未识别的改动或损坏备份会停止。全新主机采用下文的首次安装步骤。未接入页面扩展的旧机在安静窗口按原流程暂停定时器，备份并核对原件后从本版本安装工作台发布器，再选择是否接入页面扩展。

服务器没有仓库目录时，可在开发机从已审阅版本运行 `python3 -B -m deploy.auto.command` 生成独立升级命令，或加 `--restore` 生成对应恢复命令。它只打包发布器固定文件，自带 SHA-256 传输校验，在临时目录解包。生成命令不包含业务或登录文件。由管理员在以下步骤中用该命令替换运行 `upgrade.py` 的一行，暂停、核实及重新启用定时器的步骤不变。留存同版本的升级和恢复命令。

1. 核实当前发布健康、控制器无 `interrupted.json`、页面无 `pending`，并确认已有异机备份。暂停发布定时器，保持看板和业务计时器运行。等待 `pdd-release.service` 结束，不要中断正在进行的发布。若刚有发布失败，先查日志确认服务已恢复。
2. 运行升级。脚本会核实定时器、发布任务和快速监听都已停止，在原发布锁和 fast 安装锁内写入独立原件备份 `/var/lib/pdd-release-control/before-guarded-release.json`。保留 fast 原件、应用代码、登录逻辑、页面槽、业务库及原服务配置。升级只写两套本地受信发布器、维护锁、恢复服务及对应的 systemd 附加配置，然后重新加载配置。不会拉取代码或启停服务。
3. 检查命令结果、原件备份和工作台健康。成功后再恢复定时器。恢复时可能拉取届时已通过确认的更新。按下文核对工作台登记和页面状态。

```bash
sudo systemctl stop pdd-release.timer
sudo systemctl show -p ActiveState pdd-release.service pdd-release-watch.service pdd-release-watch.path
sudo /usr/bin/python3 -I -B deploy/auto/upgrade.py
sudo -u pdd-dashboard /usr/bin/python3 -I -B /usr/local/lib/pdd-release/worker.py health
```

升级成功并确认健康后执行 `sudo systemctl start pdd-release.timer`。已安装 fast 时再检查监听服务和路径单元状态。脚本不会变更定时器原有的开机启用设置。升级写入异常时尝试恢复本轮操作前的文件。断电或恢复不完整时保持定时器暂停，在同一审阅版本重新执行升级，或按以下方式回退，保留所有原件和恢复记录。

仅撤销本次受信程序升级时，同样先暂停发布定时器并等待任务结束，在执行升级的原版本目录运行 `sudo /usr/bin/python3 -I -B deploy/auto/upgrade.py --restore`，核实程序和服务后再启动定时器。回退以本次升级前的两套下载器为准。若其间又安装或拆除了 fast、页面扩展或其他控制器改动，先复核配套状态，不能强行覆盖。不要单独停止 `pdd-release-restore.service`，业务服务依赖它。程序回退不会回滚商户的账簿、授权或业务回执。

## 首次启用

适用于与仓库现有 [systemd 单元](../deploy/systemd/) 和 [Nginx 配置](../deploy/nginx/) 一致的主机。需要 Git 2.30 以上、系统 Python 3.10 以上、看板 Python 3.11 以上、Playwright、报表依赖与有效的域名证书。应用目录为 `/var/lib/pdd-dashboard/pdd-dashboard`，已有 `.runtime/bin/python` 和 `work/accounts/registry.db`。运行用户 `pdd-dashboard` 需要能写入上级数据目录和需变更的源码目录。

1. 在 GitHub 复核提交和工作流，限制 `main` 的推送、合并及工作流修改权限。合入的程序会以看板账户运行，可以访问该账户的业务数据。建议为主分支启用保护并审查每次变更。
2. 选在无人操作、没有同步或绑定的时间，确认同机备份与外部备份可用，并预留生成备份的磁盘空间。首次安装将立即检查最新主线。程序变更时，看板会在备份和重启期间暂时不可用，耗时与账本大小和网络有关。
3. 在腾讯云终端进入已核实提交的仓库根目录，执行以下命令。发布器只安装到本机，启动前会核对运行用户、路径、服务及软件版本。安装不会调整现有目录的属主或开放权限。

```bash
sudo bash deploy/auto/install.sh
```

安装器创建由 root 持有的 `/usr/local/lib/pdd-release/maintenance.lock`，保留既有锁的文件身份，并为业务服务、定时器及发布服务接入开机恢复依赖。安装时请区分「已启用自动检查」和「应用部署和本机健康检查成功」。前者只表明计时器已经启用。若当前应用文件已经与完整候选版本相同，会记录提交并跳过重启。网络异常、未通过检查或业务忙时可在后续周期重试。

## 接入登录、注册和团队页

每台主机只需接入一次。单独接入页面扩展会保留现有发布器和本机修复，无需重装或暂停计时器。确认工作台已经登记版本、登录服务及 Nginx 正常运行，在已审阅的固定提交目录执行以下命令。

```bash
sudo /usr/bin/python3 -I -B deploy/pages_release/install.py
```

安装器等待现有发布锁，核对并备份原件到 `/var/lib/pdd-auth-pages/original/`，把登录服务的两个 HTML 入口指向同一个版本目录，初次建立入口时保留内容。遇到未知版本或权限异常时先核实本机文件。安装器创建独立的 `pdd-pages` 系统用户，在 `pdd-release.service` 增加发布和恢复步骤，随后触发一次检查。不会重启登录服务或写入账号库。安装完成与页面更新成功分别记录。

1. 现有发布器先核验并登记工作台版本。仅改页面时，工作台无需重启。扩展只读取已登记的提交号，要求该版本与 `main` 最新提交及其成功的推送检查一致。
2. `pdd-pages` 拉取两份模板，核对文件清单、Git 对象、表单和接口。切换前再次核对主线及工作台版本。只有本机安装的控制器可写版本目录，远端提交不能改写控制器、系统服务和认证程序。审批模板时应检查内联脚本、表单提交地址和登录信息的处理方式。
3. 两份模板一起切换。控制器核对文件内容，并通过本机 HTTPS 连续两次验证 `/login`、`/join` 返回目标模板，匿名访问 `/team` 跳转登录且 `/team/api` 返回 401。不会创建用户或使用真实会话。登录后的团队操作由离线浏览器回归覆盖。
4. 页面核验失败或切换中断，先回指上次登记的两份模板。恢复页健康未通过时保留 `pending`，下轮先复查旧页。只有旧页连续通过健康检查后，才清除 `pending` 并用 `failed` 暂停该提交。修复后推送新版本。工作台与模板分别记录发布结果。网络或主线暂未就绪时由后续周期重新检查。

核对页面版本时，检查日志中是否出现「登录、邀请注册和团队页面已更新」或「页面内容一致，登记版本」。页面记录的 `sha` 应与工作台登记版本和已通过推送检查的主线一致，`pending` 和 `failed` 均应为空。

```bash
sudo journalctl -u pdd-release.service -n 25 --no-pager
sudo cat /var/lib/pdd-auth-pages/state.json
sudo /usr/bin/python3 -I -B -c "import json; print(json.load(open('/var/lib/pdd-dashboard/release-state/current.json'))['sha'])"
```

如需单独关闭页面更新，执行 `sudo /usr/bin/python3 -I -B /usr/local/lib/pdd-pages-release/install.py --detach`。它把当前核验过的模板恢复为普通文件，移除页面发布步骤，保留备份、工作台更新和定时器。

## 工作台发布范围和顺序

- 首次以 `483392d15d865a7dbe954a63e9cd29bd34b741ef` 为比对基线。逐文件接受原版、目标版本或首次缺失的程序文件。遇到未知改动或符号链接会停止。后续核对上次记录的完整摘要，仅接收能在最近 256 层历史中确认的快进。请勿在服务器上直接编辑受管源文件。
- 只更新 [文件清单](../deploy/auto/source.py) 允许的 `work/` 顶层源码、工作台图标、指定采集脚本和 `outputs/pdd-local.py`。不整目录覆盖，不发布手机安装包、独立 API 或本机发布器，不替换业务数据库、店铺目录、浏览器资料、第三方依赖和生成报表。依赖清单、登录服务、Nginx、业务 systemd 或桌面启动脚本有变更时需人工核对并安排配套升级。
- 本机受控程序由 root 持有，仅编排固定服务并记录恢复阶段。Git、候选程序导入、备份、程序替换及健康检查均使用 `pdd-dashboard` 账户。新提交无法自动覆盖 `/usr/local/lib/pdd-release` 或 systemd 单元。
- 先核实服务健康、主看板状态、登记库、绑定和业务锁。预检按列入备份的文件及 WAL 估算暂存、打包和试恢复空间，另留 256 MiB。记录并暂停原先已开启的 daily、review、repair、backup 计时器。业务写入从接单到异步任务结束持有共享维护锁。控制器尝试获取独占维护锁，遇到已受理写入就延后本次发布。取得独占锁后再次检查，持锁到两项服务都已停止，再交给备份程序获取逐店操作锁。先停 `pdd-native-web`，再停 `pdd-dashboard`。备份校验通过后重新核实远程提交和主线回执，逐个原子替换文件，并按相反顺序恢复服务。登录服务与 Nginx 保持运行。
- 通过回环地址连续两次核验主看板身份、工作台页面和脚本摘要、无工作空间的公网请求被拒绝、TLS 证书、登录跳转及表单。登录模板核准和工作台健康检查共用 HTML 表单规则，允许合法引号和空白差异。检查完成后恢复原有计时器。匿名检查不登录平台、不发起采集、不重算历史数据。
- 突然断电后，`pdd-release-restore.service` 作为一次性的开机前置任务，先离线恢复写入中断的源码、回指原认证页。无法恢复时不会启动依赖它的服务或业务计时器。离线步骤不调用 GitHub、不启动应用、不发送 HTTP 请求。它保留工作台恢复记录和页面待核标记，待启动后由发布器在线复核并恢复原有计时器。需要立即复核时，先确认前置任务成功，再运行 `sudo systemctl start pdd-release.service`。

## 核对和暂停

```bash
sudo systemctl list-timers --all pdd-release.timer
sudo journalctl -u pdd-release.service -n 50 --no-pager
sudo python3 -I -c 'import json; print(json.load(open("/var/lib/pdd-dashboard/release-state/current.json"))["sha"])'
```

提交号应与成功的发布日志和 GitHub 上的 `main` 一致。首次部署未完成时可能尚无记录。立即重新检查可执行 `sudo systemctl start pdd-release.service`。要暂停后续发布，执行 `sudo systemctl disable --now pdd-release.timer`。暂停不会中断已经开始的检查或发布。恢复用 `sudo systemctl enable --now pdd-release.timer`。升级已接入页面扩展的发布器时，按上文的现有主机升级步骤执行。

## 失败与回退

| 情形 | 处理方式 |
| --- | --- |
| 网络、提交、测试、目录权限或本地摘要不符 | 查看日志，核实网络、版本和目录权限。保留人工改动，先在副本中与已发布版本比对。不要递归修改整个数据目录的权限。 |
| 停机或备份失败、中断或备份超时 | 恢复旧程序并检查健康。同一候选不再自动停机重试。核实空间、备份耗时、账簿完整性和服务状态后再解除。 |
| 停机后主线或回执复核失败 | 恢复旧程序，首次延后 15 分钟，第二次延后 60 分钟，第三次失败暂停该提交。新提交单独判断。 |
| 写入中断或新版健康检查失败 | 从 `/var/lib/pdd-dashboard/release-state/previous` 按清单恢复实际旧源码，记录 `failed.json`，暂停自动重试该提交。修复后提交新版本。 |
| 回退失败或旧服务仍不健康 | 保留 `/var/lib/pdd-release-control/interrupted.json`，后续检查优先尝试恢复。检查冲突、磁盘和日志，勿删除恢复记录或强制覆盖。服务未恢复前原定时任务可能保持暂停。 |
| 发布完成后发现业务问题 | 暂停更新和受影响的写入。核实数据库兼容性并在隔离副本演练，使用新的修复或还原提交走同一发布检查。 |

控制器在停机前先写入 `/var/lib/pdd-dashboard/release-state/predeploy-failure.json`。记录含 `sha`、`phase`、`attempt` 与 `retry_at`，捕获错误时保留错误类型。不能写入记录就不停止业务服务。切换成功后清除记录。异常断电留下的 `stopping` 阶段也会阻止同一版本再次自动停机。

需要重试同一版本时，先解决故障并确认备份可用，暂停发布定时器，等当前任务结束并确认没有 `interrupted.json`。核实所记录的 SHA、阶段与当前目标一致后，以 `pdd-dashboard` 身份将 `predeploy-failure.json` 改名为带时间戳的留档文件，再启动定时器。不要移动 `failed.json`、`interrupted.json` 或页面 `state.json`。已回退版本仍应以修复提交重新发布。

部署前的同机数据快照位于 `/var/lib/pdd-dashboard/predeploy-backups`，保留最近 5 个可识别的包。内含清单、已校验的店铺备份包及存在的主看板数据和生成文件。店铺包可按[备份与恢复说明](../README.md#备份和恢复)解包到全新目录。浏览器授权、登录成员库、主机配置和异机备份另行管理。**程序自动回退不覆盖账本**。如新版本已产生业务写入，需核实新旧格式、冲突记录和人工调整，按[回归清单](REGRESSION.md)先在副本核对同一时点的各库，再决定是否恢复或补采。
