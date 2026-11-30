"""Reference-based v11 thumbnail compositor. Never horizontally squash text."""
from pathlib import Path
import hashlib
from PIL import Image, ImageDraw, ImageFont
from .fonts import find_font_face
from .v11_config import config

def reference_files(assets_dir):
    names=("REF_01_サムネ一覧.webp","REF_02_理想フォント.webp")
    root=Path(assets_dir).resolve()
    refs=[]
    for name in names:
        path=root/name
        if not path.is_file(): raise RuntimeError("V11_THUMBNAIL_REFERENCE_REQUIRED:"+name)
        with Image.open(path) as im:
            im.load()
            if min(im.size)<250: raise RuntimeError("V11_REFERENCE_TOO_SMALL")
            refs.append({"path":str(path),"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"size":list(im.size)})
    return refs

def make_layer(text,path,index,size,color):
    font=ImageFont.truetype(str(path),size,index=0 if index is None else index)
    # A real heavy glyph plus a modest same-color emboldening and separate black rim.
    fill_stroke=max(2,round(size*.025))
    rim=max(6,round(size*.085))
    scratch=Image.new("RGBA",(1,1))
    d=ImageDraw.Draw(scratch)
    bb=d.textbbox((0,0),text,font=font,stroke_width=fill_stroke+rim)
    pad=8
    layer=Image.new("RGBA",(bb[2]-bb[0]+pad*2,bb[3]-bb[1]+pad*2))
    xy=(pad-bb[0],pad-bb[1]); d=ImageDraw.Draw(layer)
    d.text(xy,text,font=font,fill=color,stroke_width=fill_stroke+rim,stroke_fill="black")
    d.text(xy,text,font=font,fill=color,stroke_width=fill_stroke,stroke_fill=color)
    box=layer.getchannel("A").getbbox()
    if not box: raise ValueError("empty glyphs")
    return layer.crop(box),rim,fill_stroke

def compose(background,lines,output,preview,assets_dir):
    cfg=config()["thumbnail"]
    if len(lines)!=3 or any(not isinstance(x,str) or not x.strip() or x!=x.strip() or "\n" in x for x in lines):
        raise ValueError("V11_THUMBNAIL_REQUIRES_3_NONEMPTY_HORIZONTAL_LINES")
    refs=reference_files(assets_dir)
    bg=Image.open(background).convert("RGBA")
    if bg.size!=(1080,1920): raise ValueError("V11_THUMBNAIL_CANVAS")
    path,index=find_font_face()
    colors=cfg["colors"]
    targets=(.88,.94,.94)
    max_sizes=(170,330,330)
    min_heights=(94,125,125)
    layers=[]; records=[]
    for i,(line,color,target,max_size,min_h) in enumerate(zip(lines,colors,targets,max_sizes,min_heights),1):
        size=max_size
        while size>=64:
            layer,rim,bold=make_layer(line,path,index,size,color)
            if layer.width<=round(1080*target) and layer.height<= (250 if i==1 else 320):
                break
            size-=2
        if size<64 or layer.height<min_h:
            raise RuntimeError("V11_THUMBNAIL_COPY_TOO_LONG_OR_SMALL_LINE_"+str(i))
        layers.append(layer)
        records.append({"line":i,"font_size":size,"stroke":rim,"fill_embolden":bold,"horizontal_scale":1.0,
                        "rotation_deg":0,"color":color})
    gap=14
    total=sum(im.height for im in layers)+gap*2
    y=round(1920*cfg["target_center_y_ratio"]-total/2)
    for im,record in zip(layers,records):
        x=round((1080-im.width)/2)
        box=[x,y,x+im.width,y+im.height]
        if box[0]<0 or box[1]<0 or box[2]>1080 or box[3]>1920:
            raise RuntimeError("V11_THUMBNAIL_OUTSIDE_CANVAS")
        bg.alpha_composite(im,(x,y)); record["bbox"]=box; y+=im.height+gap
    center=(records[0]["bbox"][1]+records[-1]["bbox"][3])/2/1920
    width=max(r["bbox"][2]-r["bbox"][0] for r in records)/1080
    low,high=cfg["target_width_ratio"]
    if not low<=width<=high or abs(center-cfg["target_center_y_ratio"])>cfg["center_tolerance_ratio"]:
        raise RuntimeError("V11_THUMBNAIL_REFERENCE_GEOMETRY_FAIL")
    output=Path(output); preview=Path(preview)
    output.parent.mkdir(parents=True,exist_ok=True)
    bg.convert("RGB").save(output,quality=97,subsampling=0)
    bg.convert("RGB").resize((270,480),Image.Resampling.LANCZOS).save(preview,quality=96,subsampling=0)
    from .fonts import TARGET_FULL_NAME
    return {"font_name":TARGET_FULL_NAME,"font_path":str(path),"font_collection_index":index,
            "canvas":"1080x1920","lines":records,"small_preview":str(preview),"small_readability":"PENDING",
            "real_font_composite":True,"thumbnail_sha256":hashlib.sha256(output.read_bytes()).hexdigest(),
            "output":str(output),"reference_files":refs,"center_y_ratio":center,"max_width_ratio":width,
            "geometry_result":"PASS","no_horizontal_compression":True}

def strict_semantic(report, checks):
    return report.get("result")=="PASS" and all((report.get("checks") or {}).get(k)=="PASS" for k in checks)
