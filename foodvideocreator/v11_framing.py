"""Conservative framing from verified per-frame subject boxes.

A fixed crop avoids camera jitter; only choose a crop if every supplied
subject box plus margin fits. Otherwise preserve the full frame.
"""
import math

def framing(rows, width, height):
    if width*16==height*9:
        return {"retain_width":1.0,"crop_center":.5,"mode":"native"}
    if width/height<=9/16:
        return {"retain_width":1.0,"crop_center":.5,"mode":"full_width"}
    valid=[r for r in rows if r.get("scene") not in {"black","outro"}]
    boxes=[]
    for row in valid:
        b=row.get("subject_box")
        if not isinstance(b,list) or len(b)!=4 or any(type(x) not in (float,int) or not math.isfinite(x) for x in b):
            return {"retain_width":1.0,"crop_center":.5,"mode":"unverified_full_width"}
        if not 0<=b[0]<b[2]<=1000 or not 0<=b[1]<b[3]<=1000:
            return {"retain_width":1.0,"crop_center":.5,"mode":"unverified_full_width"}
        boxes.append(b)
    if not boxes:return {"retain_width":1.0,"crop_center":.5,"mode":"full_width"}
    left=max(0,min(b[0] for b in boxes)/1000-.05)
    right=min(1,max(b[2] for b in boxes)/1000+.05)
    for retain in (.75,.8):
        if right-left>retain:continue
        # Account for FFmpeg even-width rounding before determining bounds.
        pixels=int(width*retain)//2*2
        if pixels<2:continue
        low=max(0,math.ceil(right*width-pixels))
        high=min(width-pixels,math.floor(left*width))
        if low>high:continue
        x=min(high,max(low,round((left+right)*width/2-pixels/2)))
        return {"retain_width":retain,"crop_center":(x+pixels/2)/width,"mode":"tracked_subject_union",
                "crop_x":x,"subject_bounds":[left,right],"covered_frames":len(boxes)}
    return {"retain_width":1.0,"crop_center":.5,"mode":"subject_spans_full_width","covered_frames":len(boxes)}
