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

一台专用的虚拟机，只做 runner，不放别的东西、不放别的凭据。

```shell
gcloud compute instances create <实例名> \
  --zone=<区域> --machine-type=n2-standard-4 \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=100GB \
  --enable-nested-virtualization          # Android 模拟器要 KVM；N2 等 Intel 机型才支持
```

- 4 vCPU、16 GB 内存够跑全量测试和模拟器；只设 `LINUX_RUNNER` 的话 2 vCPU、8 GB 也行。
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

## 作业之间的清理

GitHub 托管的机器每个作业都是新的，自托管的不是。上一个作业留下的容器、kind 集群、模拟器、下载的包，下一个作业还看得见。两种办法：

- **一次性 runner**（`config.sh --ephemeral`）：跑完一个作业就注销，要有东西重新注册它（拿注册令牌要仓库的管理权限，这个凭据就放在了这台机器上）。
- **作业结束时清理**：在 runner 目录的 `.env` 里写 `ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/home/runner/cleanup.sh`，脚本里删掉作业的临时目录、`docker ps -aq | xargs -r docker rm -f`、`kind delete clusters --all`。

至少做第二种。

## 切换和切回

| 要做的 | 怎么做 |
|---|---|
| 切过去 | 注册 runner，设变量，在 Actions 页面启用被关掉的工作流 |
| 临时切回 GitHub 的机器 | 把变量清空 |
| 仓库要公开了 | 不用改 workflow；注销 runner、删掉变量、关掉这台虚拟机 |
