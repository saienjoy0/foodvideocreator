"""Validated handoff for a separately AI-reconstructed thumbnail background.

External generation is a quota fallback, not an approval. The standard
independent visual QA and all later user approval gates still apply.
"""
from pathlib import Path
from PIL import Image,ImageOps
from .artifacts import sha256_file
from .assets import latest_asset,import_asset
from .db import get_state
from .v11_admission import require_master

def register_background(con,project,source,private_dir):
    state=get_state(con,project)
    if state["stage"]!="THUMBNAIL_BG" or state["substate"]!="BLOCKED":
        raise RuntimeError("V11_EXTERNAL_BACKGROUND_ONLY_AT_BLOCKED_BG")
    if con.execute("SELECT 1 FROM gates WHERE project_id=? AND status='OPEN'",(project,)).fetchone():
        raise RuntimeError("V11_OPEN_USER_GATE")
    main=latest_asset(con,project,"MAIN_SOURCE")
    if not main:raise RuntimeError("MAIN_SOURCE_REQUIRED")
    require_master(main["path"],main["metadata"])
    source=Path(source)
    root=Path(private_dir);root.mkdir(parents=True,exist_ok=True)
    with Image.open(source) as im:
        im.load()
        if min(im.size)<480 or abs(im.width/im.height-9/16)>.035:
            raise RuntimeError("V11_EXTERNAL_BACKGROUND_ASPECT_OR_SIZE")
        image=ImageOps.fit(im.convert("RGB"),(1080,1920),Image.Resampling.LANCZOS)
        tmp=root/"background.pending.png";image.save(tmp)
    digest=sha256_file(tmp)
    dst=root/(digest+".png");tmp.replace(dst)
    return import_asset(con,project_id=project,role="V11_GENERATED_BACKGROUND",path=dst,
                        metadata={"master_sha256":main["sha256"],"source_sha256":sha256_file(source),
                                  "external_generated":True,"independent_qa_required":True})

def use_background(con,project,out):
    asset=latest_asset(con,project,"V11_GENERATED_BACKGROUND")
    if not asset:return None
    main=latest_asset(con,project,"MAIN_SOURCE")
    if not main or asset["metadata"].get("master_sha256")!=main["sha256"]:
        raise RuntimeError("V11_EXTERNAL_BACKGROUND_WRONG_MASTER")
    if sha256_file(asset["path"])!=asset["sha256"]:
        raise RuntimeError("V11_EXTERNAL_BACKGROUND_CHANGED")
    with Image.open(asset["path"]) as im:
        im.load()
        if im.size!=(1080,1920):raise RuntimeError("V11_EXTERNAL_BACKGROUND_BAD_CANVAS")
        im.convert("RGB").save(out,quality=97,subsampling=0)
    return {"mode":"B","generation_provider":"external_ai_handoff","asset_sha256":asset["sha256"],
            "independent_qa_required":True}
