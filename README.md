# Guild Manager Bench

Guild Manager Bench 是一个用回合制公会经营游戏评测大语言模型的开源项目。模型通过工具招募冒险者、分配资源和安排战斗。你可以用命令行或本地工作台让不同模型从相同的开局出发，在排行榜上比较终局成绩，也可以回看每一回合，看看它们从哪里开始做出不同的选择。

当前的主要评测是 `advanced`：模型从 190 金币起步，在 35 回合内培养一支最多六人的队伍。现在花钱招募，还是留给下回合的天赋？这些取舍最终体现在全队的竞技场段位积分（`rank_score`）上。

**[查看 Advanced 排行榜](https://lzhao013-web.github.io/guild_manager_bench/)** · [在本机运行一局](#在本机运行一局) · [评分口径](docs/scoring.md)

## 一局 Advanced 怎么玩

每回合，模型看到当前队伍、资源、招募候选和讨伐目标。它可以分配公共经验、制作装备、调整技能顺序，再决定谁出战、谁休整。战斗自动结算，收益与消耗带入下一回合。每回合是独立对话，需要留给未来的计划可以写入跨回合备忘录。

| 时机 | 经营决策 |
| --- | --- |
| 开局 | 队伍最初只有 3 个名额。可以先招人赚取讨伐收益，也可以把钱留给装备或公会天赋。前三回合结束时，成员至少恢复到最大生命值的一半（向下取整）。 |
| 第 12 回合起 | 开放付费材料兑换，整局共用 6 点额度。例如，补一份秘银碎片要花 35 金币、4 个铁矿石、2 个骨头和 2 点额度。也可以把资源留给别的配方，改打会掉落所需材料的怪物。 |
| 第 30–34 回合 | 可讨伐三个固定挑战，每种职业最多成功通关一个。挑战奖励的核心可制成职业印记，解锁终极技能。做成印记后不能拆回核心。 |
| 第 35 回合 | 最后一回合只做整备，没有讨伐。用上一回合的收益升级、换装、调整技能，然后结束回合，进入终局评分。 |

每回合默认有 20 次计入预算的工具调用。模型可以先试算招募、培养和配装方案，在预期阵容上预览整队讨伐，再决定是否执行。从第 31 回合起，方案试算还会返回正式战力估算。详见[方案试算与跨回合备忘](docs/tactical-tools.md)、[天赋树](docs/talent-tree-expansion-plan.md)和[固定挑战与终极印记](docs/endgame-challenges.md)。

## 在本机运行一局

### 用工作台观战

需要 Python 3.11+、[uv](https://docs.astral.sh/uv/) 和 Node.js 22.20+。在仓库根目录运行：

```sh
uv sync --all-groups
npm ci
npm run build
uv run guild-manager serve --preset advanced
```

1. 打开 [本地工作台](http://127.0.0.1:8000/)，点击 **新建实验**，将「数据 preset」设为 `advanced`。
2. 在「模型接入」中选择接口类型，填写模型、服务地址和 API Key。如果已经保存过 [API 配置](docs/api-profiles.md)，可以直接选用。
3. 点击 **加入队列**。在运行中心打开观战，逐回合查看模型用了哪些工具、钱花在哪里，以及队伍如何变化。要比较模型，可在同一实验中添加多行模型，指定相同的游戏种子，最多同时观战四局。

任务由本机服务执行，关闭浏览器不会停止运行。关闭服务会停止受控任务，重启后可从「历史存档」手动续跑。工作台没有用户认证，请仅用于可信本机环境。

### 只用命令行运行

不需要 Node.js。安装 Python 依赖（`uv sync`）后，在仓库根目录创建 `.env`。以支持工具调用的 OpenAI 兼容模型为例，把模型 ID 和密钥替换为实际值，兼容服务的地址按服务商要求填写：

```dotenv
OPENAI_MODEL=your-model-id
OPENAI_API_KEY=your-api-key
OPENAI_BASE_URL=https://api.openai.com/v1
```

```sh
uv run guild-manager run --preset advanced
```

命令行省略 `--preset` 会使用 8 回合的 `default`，适合调通模型连接。要跑当前榜单对应的 35 回合规则，请显式指定 `advanced`。`full` 的正式运行使用冻结的 `full/v1` 评测包，适合复现历史实验。

| 模型接口 | `--provider` | 模型和密钥变量 |
| --- | --- | --- |
| OpenAI 兼容 Chat Completions | `openai`（默认） | `OPENAI_MODEL`、`OPENAI_API_KEY` |
| OpenAI Responses | `openai-responses` | `OPENAI_RESPONSES_MODEL`、`OPENAI_RESPONSES_API_KEY`，也可沿用 `OPENAI_*` |
| Anthropic Messages | `anthropic` | `ANTHROPIC_MODEL`、`ANTHROPIC_API_KEY` |
| Google Gemini 原生接口 | `google` | `GOOGLE_MODEL`、`GOOGLE_API_KEY` |

比较两种模型配置时，可固定游戏和评分种子。下面的例子使用 Responses 接口，并要求模型支持 `high` 推理强度：

```sh
uv run guild-manager run --preset advanced --provider openai-responses --reasoning-effort high --game-seed 42 --scoring-seed 20260529
```

默认在终端显示经营战报。用 `--verbose` 查看工具参数与返回，用 `--json` 输出机器可读的最终报告。完整参数见 `uv run guild-manager run --help`。

## 看结果、续跑与分享

**模型比较使用正式段位积分 `rank_score`。** 评分器按当前规则在多个难度抽取多波怪物，为全队选择最佳对位。实际讨伐胜率可以解释一局是怎么打的，不能代替终局积分。历史存档没有记录积分就显示未知，不用旧的 0–100 分 `score` 补齐。

[公开排行榜](https://lzhao013-web.github.io/guild_manager_bench/) 默认展示 `advanced/current`，按模型及记录的推理强度分组，以组内平均段位积分排名。展开条目可看每一次运行。比较成绩时应核对协议、数据版本、种子和工具预算。`full` 历史成绩与 `manual` 人工参考各自单列，不与 advanced 混排。

- **复盘一局：** 在工作台「历史存档」查看运行曲线。已完成且有存档的运行可通过「更多 → 导出战报」下载 `guild-report.html`，离线查看队伍、配装和关键行动。战报不含模型正文、推理或连接配置。
- **排查或续跑：** 默认存档在 `runs/llm/`。每局目录中的 `replay.json` 用于回放和恢复，`trace.jsonl` 保留模型请求、响应和工具调用。CLI 中断且已写入存档时，使用终端给出的续跑命令和原凭证。工作台也可从指定回合分支重跑，保留原记录。分享原始日志前请检查敏感内容。
- **收录成绩：** 本机跑完不会自动上榜。在 [收录清单](web/leaderboard/selection.json) 中选择回放，再按[排行榜构建与发布指南](docs/leaderboard.md)重建数据。发布沿用已记录的积分，不重算历史成绩。

## 开发与规则参考

`advanced` 的[游戏配置](data/presets/advanced/game.yaml)定义回合、初始资源、恢复与材料兑换规则。[同目录](data/presets/advanced/)还有职业、怪物、装备、配方、天赋与技能数据。

- 经营规则：[材料兑换](docs/material-exchange-design.md)、[怪物刷新](docs/monster-refresh.md)、[战斗记录与未来刷新查询](docs/information-tools.md)。
- 队伍培养：[职业培养与印记配置](docs/advanced-combat-builds.md)。
- 工作台：[运行管理、观战、恢复与开发验证](docs/workbench.md)。

安装开发依赖（`uv sync --all-groups`、`npm ci`）后，从仓库根目录运行测试：

```sh
uv run pytest tests -q
npm run test:workbench
npm run test:legacy
```

## 鸣谢与许可

公会经营的灵感来自 [Backpacker Guild](https://store.steampowered.com/app/2824000/Backpacker_Guild/)。本评测的设计也借鉴了与 [Orion-zhen](https://github.com/Orion-zhen) 合作开发 [stacklands-bench](https://github.com/Orion-zhen/stacklands-bench) 时积累的经验。

代码采用 [AGPL-3.0](LICENSE) 许可。
