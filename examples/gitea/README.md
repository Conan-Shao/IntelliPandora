# 用 ipandora 测 Gitea

30 条用例，测一个真实的开源服务：接口、权限、页面、并发、故障、页面性能。怎么一步一步写出来的，见[教程：测一个真实的服务](../../docs/guide/tutorial-service.md)。

```shell
pip install "intellipandora[web,parallel]"
python -m playwright install chromium
cd examples/gitea
ipandora run tests --workers 4
```

需要 Docker（Compose v2.20 或更新）。第一次运行会拉三个镜像，约 100 MB。Gitea 由用例自己起、自己关，每个进程一套，只监听本机；管理员和用户的口令每次运行随机生成。

有一条用例标了 `xfail`：几个人同时合并同一个合并请求时，Gitea 28.5.0 给后到的回 500，而不是 405。这是 Gitea 的真实缺陷，修好以后这条用例会失败，提醒去掉标记。
