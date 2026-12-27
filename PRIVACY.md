# 蓝宝石联机平台隐私政策

安装或首次启动时，自动联网默认关闭。可在「隐私设置」中开启，大厅和天梯自动刷新立即生效，启动检查于下次启动时执行。关闭后不再发起新的自动请求，已发出的请求和已建立的房间不受影响。手动使用联网功能仍会发出相应请求。接收服务可看到你的 IP 地址、请求时间和请求内容。

## 自动联网与手动操作

- 战绩与天梯。开启自动联网后，客户端检测到登录或切换 Steam 账号时，会将你的 Dota 2 账号 ID 发给 lykfw.vip 查询公开战绩，并定期下载天梯榜。手动查看或刷新战绩也可能发送所查玩家的 ID。
- 地图。开启后，客户端在启动时检测到 Dota 2 就会向 Steam 查询工坊项目 2068130513 的版本。地图管理和联机准备也会检查版本。查询失败时可能改向已配置的中继查询。选择下载时，DepotDownloader 会连接 Steam 获取地图。
- 更新。开启后，启动时会访问配置的更新源（默认 GitHub）获取版本清单。也可手动检查。选择更新后才会从发布地址或备用地址下载更新包。
- 大厅。开启后，未入房时会定期向已配置的中继查询公开房间。也可以手动刷新。

## 联机时的可见范围

创建公开房间后，大厅会显示房主昵称、人数、容量和状态，并提供可加入房间的房间码。入房、准备、对战和重连时，中继处理房间信息、网络测速和游戏流量。房内玩家可获知彼此的昵称、账号 ID 和准备状态。请仅使用信任的中继。若不希望分享这些信息，请勿建房或加入。

## 本机记录

客户端读取本机 Steam 登录信息、Dota 2 设置和游戏日志，用于识别账号和判断对局状态。%LOCALAPPDATA%\THDSapphire 下可保存隐私选择、游戏路径、含账号及重连凭据的记录、更新包、地图和下载日志。主机还会在 Dota 2 的 game/dota/scripts/thd_platform 下写入含昵称和账号 ID 的对局名单。卸载后可能仍有文件留存。对局结束并退出客户端后，可手动清理不再需要的记录。删除重连记录会使对应重连失效。

第三方服务及中继的日志和保留期限由各自运营者决定。服务链接与联系方式见文末。

# THD Sapphire Platform privacy policy

Automatic network access is off by default at installation or first launch. Enabling it in Privacy Settings turns on lobby and ladder refreshes immediately. Startup checks run at the next launch. Disabling it stops new automatic requests. Pending requests and existing rooms continue. Using online features manually still sends requests. Services can see your IP address, request time and request contents.

## Automatic and manual requests

- Player statistics. When enabled, the client sends your Dota 2 account ID to lykfw.vip when it detects a Steam login or account change to retrieve public match history. It also downloads the ladder periodically. Viewing or refreshing a profile can send the selected player's ID.
- Maps. When enabled, the client checks Steam Workshop item 2068130513 at startup if it finds Dota 2. Map management and match preparation also check the version. The configured relay may handle this request if Steam is unavailable. A requested map download uses DepotDownloader to contact Steam.
- Updates. When enabled, startup checks the configured update source (GitHub by default) for a version manifest. You can also check manually. Only choosing to update starts a package download from the release host or a mirror.
- Lobby. When enabled, the client periodically requests public listings from the configured relay while outside a room. You can also refresh manually.

## Multiplayer

The public lobby lists the owner's nickname, player count, capacity and room status. Joinable rooms expose a room code. Joining, preparing, playing and reconnecting use the relay for room data, latency tests and game traffic. Room members can see one another's nicknames, account IDs and readiness. Use a relay you trust. Avoid creating or joining rooms if you do not wish to share this information.

## Local records

The client reads local Steam sign-in information, Dota 2 settings and game logs to identify the account and track match status. %LOCALAPPDATA%\THDSapphire may contain privacy preferences, game paths, account IDs, reconnect tokens, updates, maps and download logs. Hosts also write rosters with nicknames and account IDs under game/dota/scripts/thd_platform in Dota 2. Files may remain after uninstalling. After the match ends and the client exits, you can remove unwanted records. Removing reconnect records prevents their use for rejoining.

Service and relay operators control their own logging and retention.

## 服务与联系 / Services and contact

- [Steam 隐私政策 / Steam privacy policy](https://store.steampowered.com/privacy_agreement/)
- [GitHub 隐私声明 / GitHub privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement)
- [战绩站 / Player statistics](https://lykfw.vip/) · [DepotDownloader](https://github.com/SteamRE/DepotDownloader)
- [公开反馈 / Public GitHub Issues](https://github.com/shenxia2070/thd-sapphire-platform-oss/issues)

请勿在公开反馈中贴出个人信息、房间码、重连文件或未脱敏日志。
Keep personal details, room codes, reconnect files and unredacted logs out of public issues.
