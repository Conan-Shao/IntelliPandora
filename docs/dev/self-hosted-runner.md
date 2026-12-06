# 自托管 runner

仓库是私有的时候，CI 可以跑在自己的机器上：Actions 的额度不够用，或者要用 GitHub 托管的机器给不了的东西（这台机器上的 KVM、更多的内存）。仓库一旦公开，所有作业自动回到 GitHub 托管的机器上，不用改任何东西。

`scripts/check_runners.py` 守着下面这些规则，CI 的 `layering` 作业每次都跑它。

## 哪些作业会切过去

由两个仓库变量决定（Settings → Secrets and variables → Actions → Variables）。值是 runner 的**自定义标签**（注册 runner 时用 `--labels` 给的），不是 JSON：

| 变量 | 作业 | 机器上要有 |
|---|---|---|
| `LINUX_RUNNER` | CI 的 `changes`、`test`、`test-without-ai`、`layering`、`packaging`、`version`；Security 的 `scan` | Python 能跑起来的 Ubuntu；Chromium 的系统库 |
| `PRIVILEGED_RUNNER` | CI 的 `android`、`chaos-mesh`、`netem`、`kafka`；`Android comparison` 的 `compare` | 另加 Docker、KVM、Go、Helm、kubectl、Java、Android SDK、Node.js（见下文） |

变量没设、或者设成空，这类作业照旧在 GitHub 托管的机器上跑。可以先只设 `LINUX_RUNNER`，跑稳了再设 `PRIVILEGED_RUNNER`。

**永远不切**的：

- CI 的 `tag`、Security 的 `publish`：它们有写权限（打 tag、提交安全报告）。自托管的机器在作业之间保留状态，上一个作业装的东西，下一个作业还在。
- `release.yml` 的全部作业：这里构建出来的就是 PyPI 上的包。
- `iOS acceptance`：要 macOS，自托管的 Linux 机器替代不了。

## 为什么公开后必须切回去

公开仓库谁都能开 PR，PR 里的代码会在我们的机器上、用我们的网络运行。每个 `runs-on` 都写成：

```yaml
runs-on: ${{ github.event.repository.private && vars.LINUX_RUNNER || 'ubuntu-latest' }}
```

仓库变成公开的那一刻，`github.event.repository.private` 是 false，作业回到 `ubuntu-latest`。变量不用删，但最好在公开前把 runner 也注销掉。

## 准备机器（以 Google Cloud 为例）

一台专用的虚拟机，只做 runner，不放别的东西、不放别的凭据。**不要和别的任务（比如评测）共用一台机器**：CI 会把 CPU 占满，两边的计时都会失真；作业里跑的第三方代码也能读到同一台机器上别的任务的数据。

```shell
gcloud compute instances create <实例名> \
  --zone=<区域> --machine-type=n2-standard-4 \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=100GB \
  --enable-nested-virtualization          # Android 模拟器要 KVM；N2 等 Intel 机型才支持
```

- 4 vCPU、16 GB 内存够跑全量测试和模拟器；只设 `LINUX_RUNNER` 的话 2 vCPU、8 GB 也行（`e2-standard-2`，不需要嵌套虚拟化）。
- 机器**平时关着**，要跑 CI 时再开，跑完空闲 30 分钟自己关机（见下文）。关机时只收磁盘的钱。
- 防火墙不开任何入站端口。runner 只向外连 GitHub。
- `ls -l /dev/kvm` 能看到设备，说明嵌套虚拟化开了。

## 机器上的准备

以下用有 sudo 的管理员账号做一次。runner 本身用一个**没有 sudo** 的专用用户运行：作业里的第三方代码（每个装上的包）都以这个用户的身份执行。

```shell
sudo adduser --disabled-password --gecos '' runner
```

**两种 runner 都要的**：

```shell
sudo apt-get install -y git curl unzip
# Chromium 的系统库：CI 在 GitHub 的机器上用 `playwright install --with-deps` 装，那要 sudo；
# 自托管的机器上由这里装好，作业只下载浏览器本身
python3 -m venv /tmp/pw && /tmp/pw/bin/pip install "playwright==<requirements/ci.txt 里的版本>"
sudo /tmp/pw/bin/playwright install-deps chromium-headless-shell && rm -rf /tmp/pw
```

**`PRIVILEGED_RUNNER` 另外要的**（GitHub 托管的镜像自带这些，自托管的要自己装）：

- Docker Engine，并把 runner 用户加进 `docker` 组。**`docker` 组等同于 root**：这台机器上能跑 Docker 的作业，就能拿到整台机器。这就是要分两个变量、要用专用虚拟机的原因。
- KVM：`sudo usermod -aG kvm runner`。CI 里那一步改 udev 规则的只在 GitHub 的机器上跑。
- Go（`chaos-mesh` 作业用 `go install` 从源码构建 kind）、Helm、kubectl。
- Java 17 和 Android SDK 的 cmdline-tools，`ANDROID_HOME` 写进 runner 目录下的 `.env`。系统镜像由作业自己用 sdkmanager 装。
- Node.js 22 或 24（`Android comparison` 用 `npm ci` 装 Appium）。

这些工具在 [组件登记表](../security/components.md) 里写的是"由 runner 镜像提供"。换成自托管后，版本由这台机器决定：升级它们之前，按决策 15 §3 看一遍。

## 注册 runner

在仓库的 Settings → Actions → Runners → New self-hosted runner 拿到注册命令，**以 runner 用户**在机器上执行。注册令牌只在页面上显示，不要贴进 issue、PR 或对话里。

```shell
sudo -iu runner
# 按页面上的步骤下载、校验并解压 runner，然后：
./config.sh --url https://github.com/<owner>/<repo> --token <页面上的令牌> \
  --labels <自定义标签> --name <名字> --unattended
exit
cd /home/runner/actions-runner && sudo ./svc.sh install runner && sudo ./svc.sh start
```

然后把 `<自定义标签>` 填进 `LINUX_RUNNER`（和/或 `PRIVILEGED_RUNNER`）。一台机器可以同时服务两个变量：两个变量填同一个标签。

## 平时关机，要跑时再开

机器开着的时间才收 CPU 和内存的钱。做法是：机器上装一个定时检查，**连续 30 分钟没有作业就自己关机**；要跑 CI 时你把它开起来。

**装定时检查**（管理员账号，一次）：仓库里 [`docs/dev/runner/`](runner/) 有现成的文件。

```shell
sudo install -m 755 idle-shutdown.sh /usr/local/sbin/ipandora-idle-shutdown
sudo install -m 644 idle-shutdown.service idle-shutdown.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now idle-shutdown.timer
systemctl list-timers idle-shutdown.timer          # 看到下一次检查的时间
```

- 每 5 分钟检查一次：有作业在跑（runner 起了 `Runner.Worker` 进程）就记一次"忙"；离上一次"忙"超过 30 分钟就关机。等待时间在 `idle-shutdown.service` 的 `IDLE_MINUTES` 里改。
- 刚开机的 30 分钟内不关：给 runner 时间去领关机期间排队的作业。
- 在 Google Cloud 上，从机器里关机等于"停止"实例：CPU 和内存停止计费，磁盘保留，下次开机一切照旧。

**开机**：

```shell
gcloud compute instances start <实例名> --zone=<区域>
```

或者在 Google Cloud 控制台的虚拟机列表里点"启动"。开机一两分钟后 runner 自动上线（它是 systemd 服务），领走排队的作业。

**机器关着时提交了代码**：切过去的作业在 GitHub 上显示"等待 runner"，排队等着，开机后接着跑；排队超过 24 小时 GitHub 会取消它，到时重新运行即可。急的话，把仓库变量清空，作业就回到 GitHub 托管的机器上（要用 Actions 额度）。

**手动关机**：`gcloud compute instances stop <实例名> --zone=<区域>`，或者等它自己关。

## 作业之间的清理

GitHub 托管的机器每个作业都是新的，自托管的不是。上一个作业留下的容器、kind 集群、模拟器、下载的包，下一个作业还看得见。两种办法：

- **一次性 runner**（`config.sh --ephemeral`）：跑完一个作业就注销，要有东西重新注册它（拿注册令牌要仓库的管理权限，这个凭据就放在了这台机器上）。
- **作业结束时清理**：把 [`docs/dev/runner/cleanup.sh`](runner/cleanup.sh) 复制到 `/home/runner/cleanup.sh`（`chmod 755`），在 runner 目录的 `.env` 里写 `ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/home/runner/cleanup.sh`，然后重启 runner 服务。它删掉作业的临时目录、这台机器上**所有**的容器和 kind 集群、没关掉的模拟器。只能用在只跑 runner 的专用机器上。

至少做第二种。平时关机也有帮助：每次开机，内存里的东西（没退出的模拟器等）都清掉了。

## 切换和切回

| 要做的 | 怎么做 |
|---|---|
| 切过去 | 注册 runner，设变量，在 Actions 页面启用被关掉的工作流 |
| 临时切回 GitHub 的机器 | 把变量清空 |
| 仓库要公开了 | 不用改 workflow；注销 runner、删掉变量、关掉这台虚拟机 |
