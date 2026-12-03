# 如月怜的美食连结

<img src="logo.png" width="128" height="128" alt="Food Link 玛格丽特披萨图标">

AstrBot 插件。问一句“今天吃什么”，或给出“咖喱饭、黄焖鸡、麻婆豆腐”几个候选，让机器人按你的口味选一道菜。

## 安装

- **通过 GitHub 安装**　在 AstrBot 插件管理中选择从链接安装，粘贴 `https://github.com/yomihime/astrbot_plugin_yomihime_food_link`。
- **通过 ZIP 安装**　下载 `astrbot_plugin_yomihime_food_link.zip`，在插件管理中选择从文件安装，保留原文件名并上传。[下载最新版 ZIP](https://github.com/yomihime/astrbot_plugin_yomihime_food_link/releases/latest/download/astrbot_plugin_yomihime_food_link.zip)

安装后发送 `/yfl recipe 麻婆豆腐` 可验证插件已加载。聊天命令可独立使用，自然语言选菜需要启用支持工具调用的模型。

**宿主兼容性**　插件声明支持 AstrBot 4.5.7 起的版本，不设版本上限。4.5.7 起可在聊天中推荐、查菜谱和维护菜单。4.24.1 起还可打开插件管理页，编辑菜谱和设置配图。已使用 4.5.7、4.24.1、4.26.0、4.28.0 宿主验证主要功能。

## 使用

在支持工具调用的 AstrBot 对话中启用 `yfl_food`。例如“今天想吃川菜，帮我选一道，再告诉我怎么做”。模型可调用工具选菜，再按当前人格继续对话。用户明确说喜欢或不喜欢时才记录长期反馈。“今天换一个”仅影响本轮。

| 命令 | 用途 |
| --- | --- |
| `/yfl` | 从已启用的菜单中选一道菜 |
| `/yfl pick 咖喱饭、白菜水饺` | 从给定的候选中选择 |
| `/yfl reroll` | 在同一轮中换一道 |
| `/yfl recipe 麻婆豆腐` | 按菜名或别名直接查看菜谱 |
| `/yfl recipe` | 查看当前会话最近 30 分钟内推荐给自己的最后一道菜 |
| `/yfl feedback like 麻婆豆腐` | 记录喜欢；其他选项为 `dislike`、`never`、`reset` |
| `/yfl feedback dislike tag 菜系:川菜` | 少推荐川菜。品类、食材、餐次以及管理员自定义标签也可使用。 |
| `/yfl feedback never tag 品类:面食` | 跳过标为面食的菜。用 `/yfl feedback reset tag 品类:面食` 恢复。 |
| `/yfl prefs` | 查看自己的口味设置 |
| `/yfl help` | 查看命令用法 |

默认权重为 3，喜欢加 1，最高 6；不喜欢减 1，最低 1。完全不吃（`never`）会排除该菜，包括显式候选。通过 `reset` 可以恢复。最近推荐按用户和会话隔离，保留 30 分钟。

自然对话也可以说“我不喜欢川菜”或“我完全不吃标有花生的菜”。选菜时，每个匹配标签相对默认权重的增减都会计入菜品权重，最终范围为 1 到 6。任一匹配标签被设为完全不吃，该菜就会被排除。匹配以菜单实际标签为准；临时提供且未收录的菜名没有食材或菜系信息。用 `/yfl prefs` 可查看自己的菜品和标签设置。

## 后台管理

在 AstrBot Dashboard 打开本插件的「美食菜单」页面。「公共菜单」列出菜名、标签、预设图片和启用状态。可以按菜名、别名或标签搜索，添加菜品，给现有菜品改名、换标签、停用或重新启用。保存后，下次选菜就会使用新菜单。改名保留旧名作为别名，个人口味仍关联同一道菜。

80 道预设附有家常版菜谱。新增菜品默认显示 **【暂无菜谱】**。在编辑框中填写主料与步骤，支持多行；清空后会恢复为【暂无菜谱】。用户问“番茄鸡蛋面怎么做”或追问“刚才那道怎么做”时，模型可以通过同一个 `yfl_food` 工具查询菜谱，再按当前人格组织回答。命令直接返回菜单中保存的内容。

「推荐设置」中的「随推荐发送图片」默认开启。80 道预设均附带 304 × 304 的本地 WebP 配图，每张最多 32 KiB。命令推荐可直接发送图文。自然对话中，工具把选择交给当前人格回复；普通回复随文附图，流式回复由宿主发出结束事件后补图。未配图的自定义菜品照常回复菜名。

菜单涵盖家常菜、食堂主食、地方小吃与快餐，选品参考了「是啊，吃什么」。预设图使用统一构图，新图制作与命名方式见配图说明。[参考插件](https://github.com/Sisyphbaous-DT-Project/astrbot_plugin_what_to_eat) · [配图说明](docs/food-images.md)

## 聊天中管理菜单

管理员使用 `/yfl menu add 家常豆腐 食材:豆腐 餐次:午餐` 添加菜品。通过 `/yfl menu tags 家常豆腐 菜系:川菜 食材:豆腐` 替换标签，`/yfl menu rename 旧名 新名` 改名，`/yfl menu disable 菜名` 停用。普通用户也可把菜单外的菜放进自己的候选。

## 本地安装与数据

将本仓库的插件文件连同 `pages/`、`.astrbot-plugin/` 放入 AstrBot 的 `data/plugins/astrbot_plugin_yomihime_food_link/`，在插件管理中加载插件后用 `/yfl help` 检查入口。菜单、配图开关与个人偏好保存在宿主的 `data/plugin_data/astrbot_plugin_yomihime_food_link/`。升级插件前可以备份该数据目录。
