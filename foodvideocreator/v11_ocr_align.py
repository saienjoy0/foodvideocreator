"""Bind model text overlays to measured OCR pixel positions, not guessed boxes."""
from __future__ import annotations
import unicodedata

def norm(text):
    return "".join(c for c in unicodedata.normalize("NFKC",str(text)).casefold() if c.isalnum())

def named_box(value):
    if not isinstance(value,dict) or set(value)!={"left","top","right","bottom"}:
        raise RuntimeError("SOURCE_NAMED_BOX_REQUIRED")
    return [value[k] for k in ("left","top","right","bottom")]

def align(text,words,width,height,model_box):
    target=norm(text)
    if not target:return model_box,"gemini_named"
    candidates=set()
    for i in range(len(words)):
        current="";boxes=[]
        for word in words[i:i+20]:
            value=norm(word.get("text",""))
            if not value:continue
            b=word.get("box")
            if not isinstance(b,list) or len(b)!=4 or not 0<=b[0]<b[2]<=width or not 0<=b[1]<b[3]<=height:break
            current+=value;boxes.append(b)
            if not target.startswith(current):break
            if current==target:
                x0=min(x[0] for x in boxes);y0=min(x[1] for x in boxes)
                x1=max(x[2] for x in boxes);y1=max(x[3] for x in boxes)
                candidates.add((x0,y0,x1,y1));break
    if not candidates:return model_box,"gemini_named"
    def normalized(b):return [1000*b[0]/width,1000*b[1]/height,1000*b[2]/width,1000*b[3]/height]
    if len(candidates)==1:return normalized(next(iter(candidates))),"ocr_exact_text"
    # Multiple occurrences: only an unambiguous overlapping OCR hit is safe.
    def overlaps(b):
        a=normalized(b);m=model_box
        return max(0,min(a[2],m[2])-max(a[0],m[0]))*max(0,min(a[3],m[3])-max(a[1],m[1]))
    ranked=sorted(((overlaps(b),b) for b in candidates),reverse=True)
    if ranked[0][0]<=0 or ranked[0][0]<=ranked[1][0]*1.5:raise RuntimeError("SOURCE_OCR_MATCH_AMBIGUOUS")
    return normalized(ranked[0][1]),"ocr_exact_text"

def japanese_translation(text):
    if not isinstance(text,str) or not text.strip():return False
    # Reject English-only or romanized output. Kanji-only Japanese nouns are
    # permitted; semantic language/meaning remains subject to independent QA.
    return any("\u3040"<=c<="\u30ff" or "\u3400"<=c<="\u9fff" for c in text)
