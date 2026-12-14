# personas

这个目录用于存放**本地人格提示词文件**，文件名需要和 AstrBot 里的人格 ID 对应：

```
personas/<人格ID>.md
```

插件开启 `auto_create_persona` 时，规则里的人格 ID 不存在会读取这里对应文件并自动创建人格。

这些 `.md` / `.txt` 文件已在 `.gitignore` 中忽略，用于避免把个人人设提交进仓库；本目录只会保留这份说明。
