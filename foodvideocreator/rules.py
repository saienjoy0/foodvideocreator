from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

STEP_RULES={
    "VIDEO_ANALYSIS":["01_popular_shorts.txt","02_video_analysis.txt","v1_7_video_analysis.txt"],
    "RESEARCH_RANKING":["01_popular_shorts.txt","03_research_ranking.txt","v1_7_research_ranking.txt"],
    "SELECTION_CONFIRM":["04_selection.txt","v1_7_selection_greenlight.txt"],
    "SCRIPT_DRAFT":["05_script_draft.txt","v1_7_script_editorial.txt"],
    "TIPS":["06_tips.txt","v1_7_script_editorial.txt"],
    "CTA_A":["07A_cta.txt","v1_7_script_editorial.txt"],
    "CTA_B":["07B_cta.txt","v1_7_script_editorial.txt"],
    "SCRIPT_FINAL":["08_script_final.txt","v1_7_script_editorial.txt"],
    "PRODUCTION":["09_production.txt"],
    "PUBLISHING_A":["10A_publishing.txt"],
    "PUBLISHING_B":["10B_publishing.txt"],
    "BASE_COPY":["11B_base_copy.txt","11B_reference.txt"],
    "BASE_IMAGES":["12B_base_images.txt"],
    "THUMBNAIL_BG":["13A_thumbnail_bg.txt"],
    "THUMBNAIL_TEXT":["13B_thumbnail_text.txt"],
    "FINAL":["14_final.txt"],
}

def load_rule_bundle(rules_dir:str|Path, step:str, route:str|None=None)->dict[str,Any]:
    key=step
    if step=="CTA" and route in {"A","B"}: key=f"CTA_{route}"
    files=STEP_RULES.get(key,[])
    parts=[]; paths=[]
    for name in files:
        p=Path(rules_dir)/name
        if not p.exists(): raise FileNotFoundError(f"RULE_FILE_MISSING:{p}")
        txt=p.read_text(encoding="utf-8")
        parts.append(f"\n===== {name} =====\n{txt}")
        paths.append(str(p))
    text="".join(parts)
    sha=hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {"step":step,"route":route,"files":paths,"text":text,"sha256":sha}


def load_v11_bundle(assets_dir,step,route=None):
    root=Path(assets_dir)
    files=["09_QA.txt","production_config.json"]
    if step in {"VIDEO_ANALYSIS","RESEARCH_RANKING","SELECTION_CONFIRM","SCRIPT_DRAFT","TIPS","CTA","SCRIPT_FINAL"}:
        files+=["01_人気グルメShorts分析.txt","02_CONTENT.txt"]
        if step=="VIDEO_ANALYSIS": files+=["00_元動画自動前処理.txt"]
    elif step=="PRODUCTION": files+=["03_VOICE.txt","04_VIDEO.txt"]
    elif step in {"THUMBNAIL_BG","THUMBNAIL_TEXT","FINAL"}: files+=["05_THUMBNAIL.txt","04_VIDEO.txt"]
    elif step=="PUBLISHING_A": files+=["06A_公開文_通常.txt"]
    elif step=="PUBLISHING_B": files+=["06B_公開文_BASE.txt"]
    elif step=="BASE_COPY": files+=["07B_BASE商品名説明.txt"]
    elif step=="BASE_IMAGES": files+=["08B_BASE商品画像.txt"]
    paths=[root/f for f in files]
    body="\n".join("===== "+p.name+" =====\n"+p.read_text(encoding="utf-8") for p in paths)
    return {"step":step,"route":route,"files":[str(p) for p in paths],"text":body,"sha256":hashlib.sha256(body.encode()).hexdigest()}
