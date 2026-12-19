# astock 插件目录（一切皆插件 · 增量架构）

这里每个文件夹就是一个插件，**不改现有 providers / rules / llm / paper / knowledge 结构**，放进来即可被后端发现。

## 目录规范

```text
plugins/
└─ my-plugin/
   ├─ plugin.json     # 清单：id / name / version / description / icon / entry / enabled / source / license
   ├─ plugin.py       # 入口：def register(ctx): ...
   └─ ...             # 插件自己的提示词/参考文件/资产
```

`plugin.json` 示例：

```json
{
  "id": "my-plugin",
  "name": "我的导师",
  "version": "1.0.0",
  "description": "一句话说明",
  "icon": "🎓",
  "type": "chat_skill",
  "entry": "plugin.py",
  "enabled": true,
  "license": "MIT"
}
```

`plugin.py` 示例：

```python
def register(ctx):
    ctx.register_chat_skill(
        id="my-skill",                 # 全局唯一技能 id
        name="我的导师风格",
        description="展示在 AI 导师页的说明",
        icon="🎓",
        tags=["自定义"],
        prompt_builder=lambda stock_ctx: "你是一位……（系统提示词）",
        starter_questions=["现在能买吗？", "我的持仓怎么办？"],
        max_tokens=1600,
    )
```

`prompt_builder(stock_ctx)` 拿到的 `stock_ctx` 包含：`code / name / industry / latest_quote /
decision_card（规则+LLM 最终决策卡）/ knowledge（财务/资金流/公告/新闻）/ lightgbm_model（模型分与样本外指标）`。

## 当前内置插件

| 目录 | 技能 id | 来源/许可 | 说明 |
|---|---|---|---|
| `uzi-skill/` | `uzi-skill` | 借鉴 [wbh604/UZI-Skill](https://github.com/wbh604/UZI-Skill) v3.9.4（MIT）；`uzi/` 下保留其 LICENSE、investor-cards.json、group references | 51 位投资大佬/游资评审团，作为“AI 导师”给明确操作倾向 + 理由 + 风险 |
| `ai-hedge-fund/` | `ai-hedge-fund` | 借鉴 [virattt/ai-hedge-fund](https://github.com/virattt/ai-hedge-fund)（MIT）多智能体结构，自写提示词 | 基本面/情绪/估值/技术/风控/组合经理 + 大师视角，给操作、仓位上限、失效条件 |
| `daily-analysis/` | `daily-analysis` | 借鉴 [chjm-ai/stock-daily-analysis-skill](https://github.com/chjm-ai/stock-daily-analysis-skill)（MIT）每日分析思路，自写提示词 | 技术面/基本面/资金面/消息面四段式复盘 + 今日操作清单 |

## 运行与状态

- 后端启动后自动扫描本目录；`GET /api/plugins` 列出插件与技能；`POST /api/plugins/{id}/toggle {"enabled": true/false}` 启停。
- 启停状态保存在 `data/plugins_state.json`（本地，不入 Git）；技能停用后 AI 导师页立即消失。
- 对话历史存 `chat_message` 表（`data/astock.db`），按 `code + skill_id` 分开保存；清空用 `DELETE /api/chat/{code}?skill=...`。
- 后续扩展：`PluginContext` 可继续加 `register_data_provider` / `register_factor` / `register_api_router` / `register_ui_panel` 等钩子，逐个把现有模块“插件化”即可，不需要推倒重写。
