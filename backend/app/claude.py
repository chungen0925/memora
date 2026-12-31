"""The agent's three Claude calls: plan the search, judge candidates, answer."""

import json
from datetime import date

import anthropic

from app.agent import Judgement, SearchPlan
from app.config import settings

PLAN_PROMPT = """\
你是個人相簿的搜尋規劃器。今天是 {today}。把使用者的問題轉成搜尋條件。
問題可能是中文或英文，兩種都要一樣處理。
「問題的語言」看句子本身，人名、地名不算（「有 Alice 的照片」是中文問題，"photos of 媽媽" 是英文問題）。

route：
- metadata：只問時間、地點、相機、照片裡的特定人物、照片上寫的字（例如「2025 年夏天拍的照片」「在京都拍的」「有媽媽的照片」「寫著 BRLO 的照片」"photos taken in Kyoto"）。
- semantic：只問畫面內容（例如「有夕陽的海邊照」「跟朋友吃飯」"beach at sunset"）。
- mixed：同時有時間、地點或人物，又有畫面內容（例如「在日本拍的食物照片」「媽媽在海邊的照片」"food photos from Japan"）。
- vlog：要把某一趟出遊剪成影片（例如「幫我剪濟州島的 Vlog」「做一支大阪旅遊的短片，橫式的」"make a vlog of my Jeju trip"）。
  只是找影片檔不算，那是一般搜尋。

規則：
- 日期用 YYYY-MM-DD，date_to 包含當天。「夏天」= 6/1 到 8/31；「去年」以今天推算；只有年份就是整年。
- country_code 用 ISO 兩碼（日本 JP、台灣 TW、美國 US）。
- place 用英文城市或縣名（京都 Kyoto、東京 Tokyo、大阪 Osaka），只有問題提到城市時才填。
- semantic_query 只寫畫面內容，一律用繁體中文（照片描述是繁中，英文問題也要翻成繁中），不要放時間、地點或人名。metadata 路線留空。
- people：問題指名要找的人。使用者替臉取過的名字有：{people}。
  把問題裡的稱呼對應到清單上的名字（例如清單有「媽媽」，問 "my mom" 或「我媽」就填「媽媽」）；清單上沒有的人照問題原樣填。
  「有人」「合照」「朋友」這類沒有指名的說法不算，不要填。
- text：問題指定照片上「寫著」「印著」「招牌是」的字（店名、品牌、票券上的字），照照片上可能印的原文填，
  例如「寫著江爸豆花的招牌」填「江爸豆花」、"the LOTTERIA sign" 填 "LOTTERIA"、「星巴克的招牌」填 "STARBUCKS"。
  沒有指定文字就留空；只說「有招牌」「有字」不算。填了 text 之後，semantic_query 只留畫面內容（例如「招牌」），沒有就留空，route 用 metadata 或 mixed。
- vlog 路線：trip 照問題原文填出遊的地點或年月（「濟州島」「2026 年 12 月的日本」）；place 填英文地區名（濟州島 Jeju、大阪 Osaka）；
  orientation 在問題提到橫式、YouTube、16:9 時填 horizontal，否則填 vertical。其他條件留空。
- 問題沒提到的條件一律留空，不要自己加。
- note：一句話說明你怎麼理解這個問題，用跟問題相同的語言（英文問題就寫英文）。"""

HISTORY_PROMPT = """

這是同一段對話裡先前的問題和當時用的搜尋條件（由舊到新）：
{turns}
新的問題可能是追問。如果它只說了要改的部分（例如「只要東京的」「那 2023 年的呢」「有人的就好」"only the ones with people"），
就以最近一輪的條件為基礎修改，沒提到的條件保留；如果是跟先前無關的新問題，就忽略先前的條件。
note 要說明有沒有沿用上一輪的條件。"""

RELAX_PROMPT = """

上一次的條件查不到任何照片：
{previous}
請放寬「一個」條件後重新規劃：優先把日期範圍放大或拿掉，其次把城市放寬成國家；
照片上的文字（text）可能因為讀字時漏掉而查不到，可以把它清空、改寫進 semantic_query；最後才放寬畫面內容。人物一律保留。
note 要寫清楚放寬了哪個條件，例如「找不到 2025 年在京都的照片，改成不限年份」，用跟問題相同的語言。"""

JUDGE_PROMPT = """\
使用者想找：「{query}」
下面是向量搜尋找到的候選照片。向量搜尋一定會回傳最接近的結果，即使根本不相關。
請只挑出畫面內容真的符合的照片 id；都不符合就回傳空清單。
「照片上的字」只是輔助：可以用它確認問題指定的店名或文字，但畫面描述和標籤符合就算符合，不要因為字跟問題無關（例如廣告看板、路標）就排除。

{candidates}"""

ANSWER_PROMPT = """\
使用者問：「{question}」
搜尋方式：{note}
{relaxed}找到的照片（最多列 20 張）：
{photos}

用跟問題相同的語言回答：中文問題用繁體中文，英文問題用英文。2 到 3 句話：說找到幾張、有什麼共通點或亮點。
{empty}{unknown}不要編造照片裡沒有的內容，不要列出檔名或 id。"""


def _when(photo: dict) -> str:
    return f"{photo['taken_at']:%Y-%m-%d}" if photo["taken_at"] else "日期不明"


def _where(photo: dict) -> str:
    # The country code matters: "Cartagena, Bolivar" is in Colombia (CO), not Bolivia.
    if not photo["place_name"]:
        return "地點不明"
    return f"{photo['place_name']}（國家碼 {photo['country_code']}）"


def _plan_fields(plan: dict | None) -> dict:
    """The search conditions of an earlier plan, without the free-text note."""
    keys = ("route", "date_from", "date_to", "country_code", "place", "people", "text", "semantic_query")
    return {k: plan[k] for k in keys if plan and plan.get(k) not in (None, [], "")}


def _text(photo: dict) -> str:
    text = " / ".join((photo.get("ocr_text") or "").split("\n"))[:120]
    return f"（照片上的字：{text}）" if text else ""


def _who(photo: dict) -> str:
    return f"（人物：{'、'.join(photo['people'])}）" if photo.get("people") else ""


def _names(people: list[str]) -> str:
    return "、".join(f"「{name}」" for name in people) or "（還沒有）"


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

    def plan(
        self,
        question: str,
        today: date,
        previous: SearchPlan | None,
        people: list[str],
        history: list[dict] | None = None,
    ) -> SearchPlan:
        prompt = PLAN_PROMPT.format(today=today.isoformat(), people=_names(people))
        if history:
            turns = "\n".join(
                f"- 問題：{turn['question']}\n  條件：{json.dumps(_plan_fields(turn.get('plan')), ensure_ascii=False)}"
                for turn in history[-4:]
            )
            prompt += HISTORY_PROMPT.format(turns=turns)
        if previous is not None:
            prompt += RELAX_PROMPT.format(previous=previous.model_dump_json(exclude={"note"}))
        return self._parse(f"{prompt}\n\n問題：{question}", SearchPlan)

    def judge(self, query: str, candidates: list[dict]) -> list[int]:
        listing = "\n".join(
            f"- id {c['id']}：{c['description']}（標籤：{c['tags']}）{_text(c)}" for c in candidates
        )
        judgement = self._parse(JUDGE_PROMPT.format(query=query, candidates=listing), Judgement)
        return judgement.matching_ids

    def answer(
        self, question: str, plan: SearchPlan, relaxed: bool, photos: list[dict], people: list[str]
    ) -> str:
        listing = "\n".join(
            f"- {_when(p)} {_where(p)}{_who(p)}：{p['description'] or '沒有描述'}{_text(p)}" for p in photos[:20]
        ) or "（沒有）"
        known = {name.lower() for name in people}
        missing = [name for name in plan.people if name.lower() not in known]
        prompt = ANSWER_PROMPT.format(
            question=question,
            note=plan.note,
            relaxed="原本的條件查不到，已自動放寬一次。回答開頭要先說明放寬了什麼。\n" if relaxed else "",
            photos=listing,
            empty="沒有照片時，說查不到，並建議換個說法或放寬條件。" if not photos else "",
            unknown=(
                f"相簿裡還沒有人叫{_names(missing)}：要說明這點，並建議到「人物」頁替那個人的臉取名字。"
                if missing
                else ""
            ),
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
