"""The agent's three Claude calls: plan the search, judge candidates, answer."""

from datetime import date

import anthropic

from app.agent import Judgement, SearchPlan
from app.config import settings

PLAN_PROMPT = """\
你是個人相簿的搜尋規劃器。今天是 {today}。把使用者的問題轉成搜尋條件。

route：
- metadata：只問時間、地點、相機（例如「2025 年夏天拍的照片」「在京都拍的」）。
- semantic：只問畫面內容（例如「有夕陽的海邊照」「跟朋友吃飯」）。
- mixed：同時有時間或地點，又有畫面內容（例如「在日本拍的食物照片」）。

規則：
- 日期用 YYYY-MM-DD，date_to 包含當天。「夏天」= 6/1 到 8/31；「去年」以今天推算；只有年份就是整年。
- country_code 用 ISO 兩碼（日本 JP、台灣 TW、美國 US）。
- place 用英文城市或縣名（京都 Kyoto、東京 Tokyo、大阪 Osaka），只有問題提到城市時才填。
- semantic_query 只寫畫面內容，用繁體中文，不要放時間或地點。metadata 路線留空。
- 問題沒提到的條件一律留空，不要自己加。
- note：一句話說明你怎麼理解這個問題。"""

RELAX_PROMPT = """

上一次的條件查不到任何照片：
{previous}
請放寬「一個」條件後重新規劃：優先把日期範圍放大或拿掉，其次把城市放寬成國家，最後才放寬畫面內容。
note 要寫清楚放寬了哪個條件，例如「找不到 2025 年在京都的照片，改成不限年份」。"""

JUDGE_PROMPT = """\
使用者想找：「{query}」
下面是向量搜尋找到的候選照片。向量搜尋一定會回傳最接近的結果，即使根本不相關。
請只挑出畫面內容真的符合的照片 id；都不符合就回傳空清單。

{candidates}"""

ANSWER_PROMPT = """\
使用者問：「{question}」
搜尋方式：{note}
{relaxed}找到的照片（最多列 20 張）：
{photos}

用繁體中文回答，2 到 3 句話：說找到幾張、有什麼共通點或亮點。
{empty}不要編造照片裡沒有的內容，不要列出檔名或 id。"""


def _when(photo: dict) -> str:
    return f"{photo['taken_at']:%Y-%m-%d}" if photo["taken_at"] else "日期不明"


def _where(photo: dict) -> str:
    # The country code matters: "Cartagena, Bolivar" is in Colombia (CO), not Bolivia.
    if not photo["place_name"]:
        return "地點不明"
    return f"{photo['place_name']}（國家碼 {photo['country_code']}）"


class ClaudeLlm:
    def __init__(self, client: anthropic.Anthropic, model: str | None = None):
        self.client = client
        self.model = model or settings.agent_model

    def _parse(self, prompt: str, output_format):
        response = self.client.messages.parse(
            model=self.model,
            max_tokens=4000,
            output_config={"effort": "low"},
            output_format=output_format,
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise RuntimeError(f"Claude gave no usable output: {response.stop_reason}")
        return response.parsed_output

    def plan(self, question: str, today: date, previous: SearchPlan | None) -> SearchPlan:
        prompt = PLAN_PROMPT.format(today=today.isoformat())
        if previous is not None:
            prompt += RELAX_PROMPT.format(previous=previous.model_dump_json(exclude={"note"}))
        return self._parse(f"{prompt}\n\n問題：{question}", SearchPlan)

    def judge(self, query: str, candidates: list[dict]) -> list[int]:
        listing = "\n".join(
            f"- id {c['id']}：{c['description']}（標籤：{c['tags']}）" for c in candidates
        )
        judgement = self._parse(JUDGE_PROMPT.format(query=query, candidates=listing), Judgement)
        return judgement.matching_ids

    def answer(self, question: str, plan: SearchPlan, relaxed: bool, photos: list[dict]) -> str:
        listing = "\n".join(
            f"- {_when(p)} {_where(p)}：{p['description'] or '沒有描述'}" for p in photos[:20]
        ) or "（沒有）"
        prompt = ANSWER_PROMPT.format(
            question=question,
            note=plan.note,
            relaxed="原本的條件查不到，已自動放寬一次。回答開頭要先說明放寬了什麼。\n" if relaxed else "",
            photos=listing,
            empty="沒有照片時，說查不到，並建議換個說法或放寬條件。" if not photos else "",
        )
        response = self.client.messages.create(
            model=self.model,
            max_tokens=4000,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason != "end_turn":
            raise RuntimeError(f"Claude gave no usable answer: {response.stop_reason}")
        return "".join(b.text for b in response.content if b.type == "text").strip()
