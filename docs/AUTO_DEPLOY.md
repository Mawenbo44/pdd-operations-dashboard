# 在现有 Ubuntu 看板上启用自动更新

安装一次后，服务器约每三分钟主动从公开仓库检查 `main`。只接收当前提交在 GitHub Actions 的 `Dashboard release checks` 中通过的 **push** 结果。PR 检查、手动运行、旧版本成功、正在运行或取消的任务均不能触发发布。该检查包含看板与 Chromium 回归、独立 API 测试、Flutter 分析与测试、合成 Web 联调和代码语法检查。

无需在 GitHub 保存服务器密钥、安装自托管 Runner、开放新端口或建立私网。服务器必须能直接通过 HTTPS 访问 `github.com` 和 `api.github.com`。发布器不接受远程命令，不提供 SSH 会话。

## 首次启用

适用于与仓库现有 [systemd 单元](../deploy/systemd/) 和 [Nginx 配置](../deploy/nginx/) 一致的主机。需要 Git 2.30 以上、系统 Python 3.10 以上、看板 Python 3.11 以上、Playwright、报表依赖与有效的域名证书。应用目录为 `/var/lib/pdd-dashboard/pdd-dashboard`，已有 `.runtime/bin/python` 和 `work/accounts/registry.db`。运行用户 `pdd-dashboard` 需要能写入上级数据目录和需变更的源码目录。

1. 在 GitHub 复核提交和工作流，限制 `main` 的推送、合并及工作流修改权限。合入的程序会以看板账户运行，可以访问该账户的业务数据。建议为主分支启用保护并审查每次变更。
2. 选在无人操作、没有同步或绑定的时间，确认同机备份与外部备份可用，并预留生成备份的磁盘空间。首次安装将立即检查最新主线。程序变更时，看板会在备份和重启期间暂时不可用，耗时与账本大小和网络有关。
3. 在腾讯云终端进入已核实提交的仓库根目录，执行以下命令。发布器只安装到本机，启动前会核对运行用户、路径、服务及软件版本。安装不会调整现有目录的属主或开放权限。

```bash
sudo bash deploy/auto/install.sh
```

安装时请区分「已启用自动检查」和「应用部署和本机健康检查成功」。前者只表明计时器已经启用。若当前应用文件已经与完整候选版本相同，会记录提交并跳过重启。网络异常、未通过检查或业务忙时可在后续周期重试。

## 发布范围和顺序

- 首次以 `483392d15d865a7dbe954a63e9cd29bd34b741ef` 为比对基线。逐文件接受原版、目标版本或首次缺失的程序文件。遇到未知改动或符号链接会停止。后续核对上次记录的完整摘要，仅接收能在最近 256 层历史中确认的快进。请勿在服务器上直接编辑受管源文件。
- 只更新 [文件清单](../deploy/auto/source.py) 允许的 `work/` 顶层源码、工作台图标、指定采集脚本和 `outputs/pdd-local.py`。不整目录覆盖，不发布手机安装包、独立 API 或本机发布器，不替换业务数据库、店铺目录、浏览器资料、第三方依赖和生成报表。依赖清单、登录服务、Nginx、业务 systemd 或桌面启动脚本有变更时需人工核对并安排配套升级。
- 本机受控程序由 root 持有，仅编排固定服务并记录恢复阶段。Git、候选程序导入、备份、程序替换及健康检查均使用 `pdd-dashboard` 账户。新提交无法自动覆盖 `/usr/local/lib/pdd-release` 或 systemd 单元。
- 先核实服务健康、主看板状态、登记库、绑定和业务锁。记录并暂停原先已开启的 daily、review、repair、backup 计时器，再次检查。先停 `pdd-native-web`，再停 `pdd-dashboard`。备份校验通过后重新核实远程提交和测试状态，逐个原子替换文件，并按相反顺序恢复服务。登录服务与 Nginx 保持运行。
- 通过回环地址连续两次核验主看板身份、工作台页面和脚本摘要、无工作空间的公网请求被拒绝、TLS 证书、登录跳转及表单。检查完成后恢复原有计时器。匿名检查不登录平台、不发起采集、不重算历史数据。

## 核对和暂停

```bash
sudo systemctl list-timers --all pdd-release.timer
sudo journalctl -u pdd-release.service -n 50 --no-pager
sudo python3 -I -c 'import json; print(json.load(open("/var/lib/pdd-dashboard/release-state/current.json"))["sha"])'
```

提交号应与成功的发布日志和 GitHub 上的 `main` 一致。首次部署未完成时可能尚无记录。立即重新检查可执行 `sudo systemctl start pdd-release.service`。要暂停后续发布，执行 `sudo systemctl disable --now pdd-release.timer`。暂停不会中断已经开始的检查或发布。恢复用 `sudo systemctl enable --now pdd-release.timer`。升级发布器本身时，先暂停并等服务结束，再从审阅过的版本重新执行安装命令。

## 失败与回退

| 情形 | 处理方式 |
| --- | --- |
| 网络、提交、测试、目录权限或本地摘要不符 | 查看日志，核实网络、版本和目录权限。保留人工改动，先在副本中与已发布版本比对。不要递归修改整个数据目录的权限。 |
| 备份失败或停机后主线变化 | 不切换新文件，重新启动现有程序并检查健康。 |
| 写入中断或新版健康检查失败 | 从 `/var/lib/pdd-dashboard/release-state/previous` 按清单恢复实际旧源码，记录 `failed.json`，暂停自动重试该提交。修复后提交新版本。 |
| 回退失败或旧服务仍不健康 | 保留 `/var/lib/pdd-release-control/interrupted.json`，后续检查优先尝试恢复。检查冲突、磁盘和日志，勿删除恢复记录或强制覆盖。服务未恢复前原定时任务可能保持暂停。 |
| 发布完成后发现业务问题 | 暂停更新和受影响的写入。核实数据库兼容性并在隔离副本演练，使用新的修复或还原提交走同一发布检查。 |

部署前的同机数据快照位于 `/var/lib/pdd-dashboard/predeploy-backups`，保留最近 5 个可识别的包。内含清单、已校验的店铺备份包及存在的主看板数据和生成文件。店铺包可按[备份与恢复说明](../README.md#备份和恢复)解包到全新目录。浏览器授权、登录成员库、主机配置和异机备份另行管理。**程序自动回退不覆盖账本**。如新版本已产生业务写入，需核实新旧格式、冲突记录和人工调整，按[回归清单](REGRESSION.md)先在副本核对同一时点的各库，再决定是否恢复或补采。
