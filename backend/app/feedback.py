import asyncio
import json
import os
from urllib.parse import urlsplit

REGION_LABELS = {"left_arm": "左臂", "right_arm": "右臂", "torso": "躯干", "left_leg": "左腿", "right_leg": "右腿"}
EXERCISES = {
    "freeze": ["暂停在动作末端，对照示范和练习的{part}形状。", "单独重复该动作 3 次，每次在末端停一拍。"],
    "trace": ["慢速看一遍示范，留意{part}从起点到终点的路线。", "用半速单练该片段 3 次，然后恢复原速。"],
    "sequence": ["对照示范记下该片段{part}的起点、经过位置和终点。", "分开练习这三个位置，再连续练习 3 次。"],
}


def provider():
    endpoint = os.getenv("LLM_ENDPOINT", "https://api.openai.com/v1/chat/completions")
    key, model = os.getenv("LLM_API_KEY"), os.getenv("LLM_MODEL")
    try:
        url = urlsplit(endpoint)
    except ValueError:
        return None
    if key and model and url.scheme == "https" and url.hostname and not url.username and not url.password:
        return endpoint, key, model
    return None


async def request_choices(segments, config):
    import httpx

    endpoint, key, model = config
    fields = ("id", "region", "severity", "reference_start_ms", "reference_end_ms", "evidence")
    facts = [{field: segment[field] for field in fields} for segment in segments]
    ids = [s["id"] for s in segments]
    schema = {
        "type": "object", "additionalProperties": False, "required": ids,
        "properties": {identifier: {"type": "string", "enum": list(EXERCISES)} for identifier in ids},
    }
    async with asyncio.timeout(10), httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        reply = await client.post(endpoint, headers={"Authorization": f"Bearer {key}"}, json={
            "model": model,
            "messages": [
                {"role": "system", "content": "Choose one exercise per segment. freeze: check joint shape at the endpoint. "
                 "trace: slow movement path. sequence: break the movement into three positions. Return only the requested JSON."},
                {"role": "user", "content": json.dumps(facts)},
            ],
            "response_format": {"type": "json_schema", "json_schema": {"name": "exercises", "strict": True, "schema": schema}},
        })
        reply.raise_for_status()
        choices = json.loads(reply.json()["choices"][0]["message"]["content"])
    if not isinstance(choices, dict) or set(choices) != set(ids) or any(
        not isinstance(value, str) or value not in EXERCISES for value in choices.values()
    ):
        raise ValueError("Unexpected feedback response")
    return choices


def remote_choices(segments, config):
    return asyncio.run(request_choices(segments, config))


def observation_and_exercise(segment, part):
    candidates = []
    for item in segment["evidence"]:
        reference, practice = item["reference"], item["practice"]
        delta = abs(practice - reference)
        if item["unit"] == "degree":
            candidates.append((
                .35 * delta / 180,
                f"{part}的画面夹角中位数相差 {delta:.1f}°（示范 {reference:g}°，练习 {practice:g}°）。",
                "freeze",
            ))
        elif item["metric"] == "landmark_distance":
            candidates.append((
                .45 * delta,
                f"{part}关键点与示范的位置偏差中位数为 {practice:g} 个躯干尺度。",
                "sequence",
            ))
        elif item["metric"] == "motion_amplitude":
            candidates.append((
                .20 * delta,
                f"{part}的轨迹位移幅度不同，中位数为示范 {reference:g}、练习 {practice:g}（躯干尺度）。",
                "trace",
            ))
    _, observation, exercise = max(
        candidates, key=lambda value: value[0],
        default=(0, f"这个片段的{part}动作与示范存在持续差异。", "trace"),
    )
    return observation, exercise


def feedback(segments, allowed):
    source = "rules"
    choices = {}
    config = provider() if allowed and segments else None
    if config:
        try:
            choices = remote_choices(segments, config)
            source = "llm"
        except Exception:
            # Provider errors may contain request details, so only the fallback is exposed.
            pass
    items = []
    for segment in segments:
        part = REGION_LABELS[segment["region"]]
        text, exercise = observation_and_exercise(segment, part)
        selected = choices.get(segment["id"], exercise)
        items.append({
            "segment_id": segment["id"], "observation": text, "possible_causes": [],
            "practice_steps": [step.format(part=part) for step in EXERCISES[selected]],
            "verification": f"用相同机位复拍，对齐后复查同一片段的{part}。",
            "confidence": segment["confidence"], "source": source,
        })
    return {"source": source, "items": items}
