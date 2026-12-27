# THD Sapphire Platform · 蓝宝石联机平台

Windows 10/11 x64 客户端。通过公网目录提供 1–10 人房间匹配，使用蓝宝石 5v5 地图。Dota 2 对局由玩家电脑开图，平台负责转发对局流量。这里是开发中的公开源码。已发布的 0.4.12 支持局域网和虚拟局域网，具体功能以对应版本的说明为准。

[公开下载与版本说明](https://github.com/shenxia2070/thd-sapphire-releases/releases) · [Code signing policy](CODE_SIGNING.md) · [隐私政策 / Privacy policy](PRIVACY.md)

本项目正在申请 SignPath Foundation 签名。现有下载包尚未使用该服务签名。

## 开一局

1. 每位玩家安装 Dota 2 并登录 Steam。启用自动联网时，平台启动后会检查蓝宝石公版工坊项目 2068130513。缺少地图或版本过旧时，点「地图管理」选择「前往 Steam 工坊」或「平台下载 / 更新」。安装包内不带游戏地图。
2. 两台客户端使用同一个公网中继。在平台里确认「公网大厅」显示已连接。
3. 一人设定人数并创建房间。队友可在公网大厅双击房间加入，也可以使用房间码。有人准备后会显示「准备中」，有空位时仍可加入。等待入场和游戏进行中的房间仍显示。平台自动为房主核对地图，其他队员各点「准备」。首次准备会生成约 2 GB 的联机副本。
4. 达到设定人数且全员准备后，创建房间的人点「开始」。平台检查房主与队友的网络连通性，通过后由房主加载地图，其他玩家自动连接。游戏已打开时请停在 Dota 2 主菜单，平台会切到游戏窗口并发送建房或入房指令。还没打开游戏的玩家由平台启动。
5. 开图后，等待界面左侧按平台房间名单显示玩家连接状态。绿色「已就绪」表示 Dota 已确认该玩家连接，红色「未就绪」表示尚未连接或已经断开。全员入场后留 10 秒准备，再转入选人。
6. 本地主机中途退出时，房内玩家会收到中止提示并返回平台大厅。正常结算后也会自动返回大厅，清除本局准备和重连状态。Dota 的结算画面可继续查看。若主机突然断网，平台会等约 8 秒确认失联。

从已打开的 Dota 2 加入对局时，在游戏设置中启用「控制台」并绑定单键，然后停在主菜单。平台会读取当前账号的控制台绑定，确认命令输入可用后再发送入房指令。已进入其他对局时，先回主菜单。平台会等地图加载、监听端口就绪和 Dota 游戏服务器的 Steam 认证成功，再让其他玩家连接。若被选为主机的 Dota 没有实时日志，请退出游戏后点「重试建立主机」，由平台带日志启动。

队员入房时，客户端会按 Steam 账号在本机保存上一局的重连记录，有效期 12 小时。Dota 掉线或电脑重启后，登录原 Steam 账号，点「重连上一局」。客户端先向实际的 Dota 主机确认原对局仍在运行，再发出入房指令。需要保留原地图副本，两端仍能连接公网中继，实际主机的 Dota 2 和蓝宝石都保持开启。若实际主机退出对局或重启电脑，其本地主机对局会结束。

## 部署公网测试

将 `public_server.py`、`relay.py` 和 `workshop_revision.py` 放在有公网入口的机器上，使用 Python 3.11 或更高版本，并安装 `websockets==16.0`。服务使用安全 WebSocket，只接受同一房间成员之间的转发。Dota 2 仍在玩家电脑运行。直接监听公网时，使用受信任、与域名匹配的证书启动服务。

```text
python public_server.py --bind 0.0.0.0 --port 443 --certificate fullchain.pem --private-key privkey.pem
```

构建测试版时指定 `.\build.ps1 -PublicRelayEndpoint wss://relay.example.com/relay`，或在每台测试机上把同一个地址写入与 `Sapphire.exe` 同目录的 `public-relay.txt`。也可把文件放在 `%LOCALAPPDATA%/THDSapphire`。服务没有绑定地址时平台会显示「公网中继未配置」。新版使用 `THDP-` 开头的房间码。也可用反向隧道给仅监听 `127.0.0.1:8765` 的测试服务提供 WSS 公网入口。临时测试用 `--path` 指定随机路径，并在地址中填入同一路径。

### 公网 UDP 对照测试

在有公网 IPv4 的测试节点运行同一版本的服务。WSS 可以由服务直接提供 TLS，也可以由 HTTPS 反向代理转发到本机回环地址。UDP 需要在节点的入站防火墙开放对应端口，两台测试机要能直接向其发送 UDP。

```powershell
python public_server.py --bind 0.0.0.0 --port 443 --certificate fullchain.pem --private-key privkey.pem --udp-host relay.example.com --udp-port 8766
```

两台都解压并运行同一版本的测试客户端，在程序旁的 `public-relay.txt` 写入同一个 WSS 地址。启用 UDP 的服务通过 WSS 告知客户端 UDP 地址，房间顶部显示「UDP 已连通」后再开始测速。可在同一节点用另一 WSS 端口或路径启动省略 `--udp-host` 的实例作为 WSS 对照。

测试节点使用自签名证书时，将节点的公开证书命名为 `relay-tls.pem`，与该节点的 `public-relay.txt` 一起放在程序旁。证书须覆盖 WSS 地址使用的 IP 或域名。

需要保留双向测速数据时，在两台测试机各自从解压目录的 PowerShell 启动测试版。

```powershell
$env:SAPPHIRE_NETWORK_REPORT = Join-Path $PWD 'network-report.jsonl'
Start-Process -FilePath '.\Sapphire.exe'
```

每轮每端写一行，记录转发路径、同轮随机编号、发包数及分别发起的探测往返时间。每个方向发 12 次，已发序号对应的 `null` 表示未响应。主机测评列显示两个方向中较差的第 90 百分位往返延迟和最大未响应次数。

实测时一台电脑使用家里宽带，另一台使用手机热点。依次验证公网目录、凭码加入、房主开图、进入 Dota、掉线重连和结算。服务端应能从两个不同的外部网络接收连接。

[蓝宝石公版工坊项目](https://steamcommunity.com/sharedfiles/filedetails/?id=2068130513)

## Steam 身份

客户端启动时读取当前登录的本机 SteamID，并将 Steam 昵称同步到大厅。Steam 未登录时会询问是否打开 Steam。登录后平台自动更新身份，使用当前昵称创建或加入房间。

启用自动联网并登录后，客户端用当前账号的 Dota 2 ID 查询 [蓝宝石战绩站](https://lykfw.vip/)，并在大厅突出显示当前天梯分。房内名单也显示各玩家的天梯分，点击一行即可查看该玩家的天梯、常用英雄和最近对局。定级中的玩家会有对应标记，尚未上榜时显示「暂无天梯分」。

## 地图管理

客户端向 Steam 查询工坊发布清单，检查 Steam 库中的 VPK 和本机工坊安装记录。Steam 版本查询暂时失败时，客户端显示「无法核对」，需要重新检查后才能准备。

- **前往 Steam 工坊**：在 Steam 里手动订阅或更新。下载结束后回到平台点「重新检查」。
- **平台下载 / 更新**：使用随客户端附带的开源组件 DepotDownloader，以匿名会话从 Steam 下载公开发布清单。下载支持取消和重试，进度暂不可用时显示正在处理。公版下载缓存位于当前用户 LocalAppData 下的 `THDSapphire/workshop/2068130513`，准备时可直接使用校验通过的缓存。
- 平台会对比下载清单及文件大小。工坊途中更新时，可重新下载。已有 Steam 工坊安装由 Steam 管理。

[DepotDownloader](https://github.com/SteamRE/DepotDownloader) · [Steam 工坊发布信息接口](https://partner.steamgames.com/doc/webapi/ISteamRemoteStorage#GetPublishedFileDetails)

## 测速与地图

每位玩家通过公网中继向房内每位队友发送 12 个探测包。房主与每位队友双向各收到至少 9 个响应时才会开图。网络测评列显示房主与队友之间较慢方向的往返延迟和未响应数，房主一行汇总最差链路。由创建房间的人开图，游戏流量沿当前中继路径转发。

地图准备使用已下载的工坊包，在 Dota 安装目录的 `game/dota_addons/thd_sapphire_public` 生成副本。平台会为联机副本重排与当前 Dota 冲突的旧自定义物品或技能编号。房间通过文件指纹阻止不同地图或 Dota 技能编号版本混用。就绪时会确认当前 Steam 账号，用于在游戏内关联房间名单和连接状态。

## 构建

```powershell
.\build.ps1
.\.venv\Scripts\python.exe client.py --self-test
```

- `releases/SapphireSetup.exe` 为当前用户安装包，创建桌面和开始菜单快捷方式。
- 项目根目录的 `Sapphire.exe` 可直接运行，发布目录也保留免安装版。
- `releases/SapphirePortable.zip` 为免安装压缩包，解压后双击 `Sapphire.exe`。
- `releases/update-manifest.json` 由打包脚本生成，里面的版本号与客户端和安装包相同。
- 组队准备时，客户端直接使用玩家已安装的公版地图内的等待界面。缺失时需更新地图。
- 客户端配置在当前用户的 LocalAppData 下。
- `vpk.py` 基于蓝宝石项目原有的 VPK 补丁工具，仓库附 GPL-3.0 许可。

## 发布客户端更新

公开发布使用 [GitHub Releases](https://github.com/shenxia2070/thd-sapphire-releases/releases/latest)。`update-channel.txt` 已配置固定清单地址。

1. 确定一个所有玩家都能匿名访问的固定 HTTPS 清单地址。在项目根目录创建 `update-channel.txt`，写入这一条完整地址。也可用 `.\build.ps1 -UpdateManifestUrl <清单网址>` 给单次构建指定地址。客户端会把地址打包进程序。
2. 发布新版时，修改 `client_update.py` 中的 `VERSION` 并重新打包。上传 `releases/SapphirePortable.zip` 和 `releases/update-manifest.json`。如果 ZIP 和清单在不同下载地址，`download_url` 填写 ZIP 的完整 HTTPS 下载地址。每次发布沿用原来的清单地址。
3. 启用自动联网后，客户端启动时会在后台检查更新，也可点击「检查更新」。从 0.4.9 起，点击「更新并重启」即可下载、校验、替换当前程序并自动打开新版。当前程序目录需要有写入权限。使用 0.4.8 或更早版本的玩家首次仍需解压 0.4.9。

清单包含 ZIP 的大小和 SHA-256 校验值。客户端下载时显示进度和速度，遇到中断会重试，下载源支持 HTTP Range 时继续已有进度。可通过 `build.ps1 -UpdateMirrorUrls` 提供镜像的直接 HTTPS 文件地址，地址中的 `{version}` 会替换为发布版本。将同一份 ZIP 发布到镜像后，客户端会优先尝试配置的镜像，失败后回退到 GitHub。

在 GitHub 上先创建 Release 草稿，再上传安装包、免安装压缩包、`update-manifest.json` 和对应源码 `SapphireSource.zip`，全部传完后再发布为最新正式版。构建后运行 `.venv\Scripts\python.exe release_source.py` 生成源码压缩包。压缩包包含启动器源码、构建和验证脚本，以及随包分发的 DepotDownloader 对应源码。

正式版需要 Windows 信任的 Authenticode 代码签名证书。将证书接入签名电脑的当前用户个人证书库，使用 Windows SDK 的 SignTool 和证书机构提供的 HTTPS RFC 3161 时间戳地址。签名在打包便携 ZIP 和计算更新清单之前执行。

~~~powershell
.\build.ps1 -PublicRelayEndpoint 'wss://relay.example.com/relay' `
    -SigningThumbprint '<证书指纹>' -SignToolPath '<signtool.exe 路径>' `
    -TimestampUrl '<签名服务的 HTTPS 时间戳地址>'
~~~

构建会核对便携程序和安装程序的发布者与时间戳。内部测试可以省略签名参数，并用 `-OutputDirectory .build\public-test` 将产物放在单独的目录。

安装版可从 Windows 设置的「应用」卸载。免安装版可在退出后移除解压目录。卸载后留下的设置与地图副本见[隐私政策](PRIVACY.md)。

### 用脚本上传到 Gitee

在 Gitee 的私人令牌页面创建具有仓库（projects）权限的令牌。在 PowerShell 7 运行 `.\publish-gitee.ps1 -Configure`，在隐藏输入框粘贴一次，令牌会保存在当前 Windows 用户的加密文件中。CI 也可以用自己的 `GITEE_ACCESS_TOKEN` 环境变量注入令牌。

生成客户端和源码压缩包后运行 `.\publish-gitee.ps1 -Publish`，脚本会校验本地文件、创建对应版本并上传免安装 ZIP、源码 ZIP 和版本清单。默认不带参数时只校验本地文件。中途中断可以重跑，脚本会跳过已存在的同名附件。

## 从公开源码构建

在 Windows x64 上安装包含 Tk 的 Python 3.14 和 PowerShell 7，运行 [Windows 工作流](.github/workflows/windows.yml) 中的命令即可构建和验证当前源代码。构建不需要 Steam 登录、Dota 2 或 Workshop Tools。历史目录 `panorama-source` 和脚本 `compile-waiting-ui.ps1` 仅供地图开发参考，均不参与客户端构建。

The [Windows workflow](.github/workflows/windows.yml) builds and tests the unsigned client on GitHub-hosted runners. At runtime the player supplies Dota 2 and the [Workshop map](https://steamcommunity.com/sharedfiles/filedetails/?id=2068130513). The client includes [DepotDownloader 3.4.0](https://github.com/SteamRE/DepotDownloader/releases/tag/DepotDownloader_3.4.0) as a separate helper. The build checks the archive SHA-256. The helper license is packaged with the application and the corresponding upstream source is in `third-party/`.

## 联机数据

Steam 登录状态由本机读取。使用匹配时，昵称、Steam 账号标识和房间状态会经配置的中继用于房间协调，房内名单会提供给同房玩家。公网中继接收客户端连接地址并转发 UDP 游戏流量。战绩查询使用 Dota 2 Account ID 访问蓝宝石战绩站。地图版本查询访问 Steam 工坊，客户端直查失败时可由公网中继代查。
