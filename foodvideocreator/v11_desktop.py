"""Local desktop intake for TIC v11. All media stays in the private workspace.

This is an alternative to a not-yet-available ChatGPT attachment callback.
No web server, upload to public repository, or automatic approval.
"""
from __future__ import annotations
import json
import sqlite3
import threading
import queue
import uuid
from pathlib import Path
from .v11_runtime import submit,command,job_args,runtime_env,run_cli,job_paths,resume_job
from .artifacts import sha256_file

def snapshot(root,job):
    db=job_paths(root,job)/"job.db"
    if not db.is_file():return {"stage":"NOT_STARTED","substate":"","gate":None,"artifacts":{}}
    with sqlite3.connect(db) as con:
        con.row_factory=sqlite3.Row
        state=con.execute("SELECT stage,substate FROM workflow_state WHERE project_id=?",(job,)).fetchone()
        gate=con.execute("SELECT gate_id,stage,artifact_id,artifact_sha256 FROM gates WHERE project_id=? AND status='OPEN'",(job,)).fetchone()
        artifacts={}
        rows=con.execute("SELECT s.slot,a.path,a.sha256 FROM artifact_slots s JOIN artifacts a ON a.artifact_id=s.current_candidate_id WHERE s.project_id=?",(job,))
        for row in rows:
            p=Path(row["path"])
            if p.is_file() and sha256_file(p)==row["sha256"]:artifacts[row["slot"]]=str(p)
        if gate:
            a=con.execute("SELECT path,sha256 FROM artifacts WHERE artifact_id=?",(gate["artifact_id"],)).fetchone()
            if not a or a["sha256"]!=gate["artifact_sha256"] or not Path(a["path"]).is_file() or sha256_file(a["path"])!=gate["artifact_sha256"]:
                raise RuntimeError("V11_DESKTOP_GATE_BYTES_CHANGED")
            gate={**dict(gate),"path":a["path"]}
        return {**(dict(state) if state else {"stage":"NOT_STARTED","substate":""}),"gate":gate,"artifacts":artifacts}

def approve_displayed(root,job,assets,checkout,gate_id,artifact_sha):
    gate=snapshot(root,job)["gate"]
    if not gate or gate["gate_id"]!=gate_id or gate["artifact_sha256"]!=artifact_sha:
        raise RuntimeError("V11_DESKTOP_DISPLAYED_GATE_CHANGED")
    return command(root,job,assets,checkout,"OK",expected_gate_id=gate_id,expected_artifact_sha=artifact_sha)

def launch(root,assets,checkout):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    from PIL import Image,ImageTk
    root=Path(root).expanduser()
    window=tk.Tk();window.title("TIC v11 — ローカル制作");window.geometry("960x780")
    active={"job":None,"files":[],"snapshot":None,"busy":False,"image":None}
    messages=queue.Queue()
    status=tk.StringVar(value="動画を選択してください")
    authorized=tk.BooleanVar(value=False)
    top=ttk.Frame(window,padding=12);top.pack(fill="x")
    ttk.Label(top,text="TIC v11",font=("Helvetica",20,"bold")).pack(anchor="w")
    ttk.Label(top,textvariable=status,wraplength=900).pack(anchor="w",pady=5)
    row=ttk.Frame(top);row.pack(fill="x")
    def pick():
        paths=filedialog.askopenfilenames(filetypes=[("動画","*.mp4 *.mov *.mkv *.webm *.m4v *.avi"),("全ファイル","*")])
        if paths:
            active["files"]=list(paths);active["job"]="job_"+uuid.uuid4().hex[:12];active["snapshot"]=None
            status.set(" / ".join(Path(x).name for x in paths))
            update_buttons()
    def existing():
        paths=sorted((root/"jobs").glob("*/submission.json"))
        selected=filedialog.askopenfilename(initialdir=str(root/"jobs"),title="既存案件の submission.json を選択",filetypes=[("案件","submission.json")])
        if not selected:return
        p=Path(selected).resolve()
        if p not in [x.resolve() for x in paths]:messagebox.showerror("エラー","この作業領域の案件を選んでください");return
        active["job"]=p.parent.name;active["files"]=[];refresh()
    ttk.Button(row,text="元動画を選ぶ",command=pick).pack(side="left")
    ttk.Button(row,text="既存案件を開く",command=existing).pack(side="left",padx=8)
    ttk.Checkbutton(top,text="編集・表示除去の許可がある素材です",variable=authorized,command=lambda:update_buttons()).pack(anchor="w")
    pane=ttk.Panedwindow(window,orient="horizontal");pane.pack(fill="both",expand=True,padx=12,pady=8)
    left=ttk.Frame(pane);right=ttk.Frame(pane);pane.add(left,weight=3);pane.add(right,weight=2)
    text=tk.Text(left,wrap="word",font=("Helvetica",13));text.pack(fill="both",expand=True)
    preview=ttk.Label(right);preview.pack(padx=5,pady=5)
    def show_text(s):
        text.configure(state="normal");text.delete("1.0","end");text.insert("end",s);text.configure(state="disabled")
    controls=ttk.Frame(window,padding=12);controls.pack(fill="x")
    def update_buttons():
        busy=active["busy"]; job=active["job"]; s=active["snapshot"] or {}; gate=s.get("gate")
        start.configure(state="normal" if not busy and active["files"] and authorized.get() else "disabled")
        resume.configure(state="normal" if job and s and not gate and not busy else "disabled")
        approve.configure(state="normal" if gate and not busy else "disabled")
        background.configure(state="normal" if s.get("stage")=="THUMBNAIL_BG" and s.get("substate")=="BLOCKED" and not busy else "disabled")
        for b in bgm_buttons:b.configure(state="normal" if job and s.get("stage") in {"SCRIPT_FINAL","PRODUCTION"} and not gate and not busy else "disabled")
        for b in intake_buttons:b.configure(state="disabled" if busy else "normal")
    def work(fn):
        if active["busy"]:return
        active["busy"]=True;status.set("処理中 — このウィンドウを閉じないでください");update_buttons()
        def execute():
            try:messages.put(("result",fn()))
            except Exception as e:messages.put(("error",str(e)))
        threading.Thread(target=execute,daemon=True).start()
    def refresh():
        job=active["job"]
        if not job:return
        try:s=snapshot(root,job)
        except Exception as e:show_text(str(e));return
        active["snapshot"]=s
        gate=s["gate"];arts=s["artifacts"]
        status.set(f'{job} ｜ {s["stage"]} ｜ {s["substate"]}')
        lines=[]
        if gate:
            lines.append("承認待ち: "+gate["stage"])
            p=Path(gate["path"])
            if p.suffix.lower()==".json":
                data=json.loads(p.read_text(encoding="utf-8"))
                lines.append(data.get("display_text") or data.get("text") or json.dumps(data,ensure_ascii=False,indent=2))
        for slot in ("SCRIPT_FINAL","PUBLISHING_A","PUBLISHING_B"):
            if slot in arts and (not gate or gate["path"]!=arts[slot]):
                d=json.loads(Path(arts[slot]).read_text(encoding="utf-8"))
                lines.extend([slot,d.get("display_text") or d.get("text") or json.dumps(d,ensure_ascii=False,indent=2)])
        if "FINAL_VIDEO" in arts and s["stage"] in {"PUBLISHING_A","PUBLISHING_B"} and s["substate"]=="COMPLETE":lines.extend(["最終動画",arts["FINAL_VIDEO"]])
        show_text("\n\n".join(lines) or "制作状況を確認中です。")
        p=(gate["path"] if gate and Path(gate["path"]).suffix.lower() in {".jpg",".jpeg",".png",".webp"} else arts.get("THUMBNAIL_TEXT") or arts.get("THUMBNAIL_BG"))
        if p:
            with Image.open(p) as im:
                im.thumbnail((270,480))
                active["image"]=ImageTk.PhotoImage(im.copy())
            preview.configure(image=active["image"])
        else:preview.configure(image="")
        update_buttons()
    def start_job():
        job=active["job"];files=list(active["files"]);permission=authorized.get()
        work(lambda:submit(root,job,assets,checkout,files,authorized=permission))
    def user_cmd(value):
        job=active["job"];work(lambda:command(root,job,assets,checkout,value))
    def approve_now():
        g=(active["snapshot"] or {}).get("gate")
        if not g:return
        job=active["job"];work(lambda:approve_displayed(root,job,assets,checkout,g["gate_id"],g["artifact_sha256"]))
    def external():
        p=filedialog.askopenfilename(filetypes=[("画像","*.png *.jpg *.jpeg *.webp")])
        if not p:return
        job=active["job"]
        _,args=job_args(root,job,assets,checkout);env=runtime_env(root);env["FVC_MEDIA_EDIT_AUTHORIZED"]="1"
        work(lambda:run_cli(args+["background-handoff",p],checkout,env))
    def poll():
        try:
            kind,value=messages.get_nowait()
        except queue.Empty:pass
        else:
            active["busy"]=False
            refresh()
            if kind=="error":messagebox.showerror("停止・再開可能",value[:1500])
            elif value:
                # Preserve actionable blocked reasons without falsely reporting completion.
                def find_stop(obj):
                    if isinstance(obj,dict):
                        if obj.get("status") in {"BLOCKED","WAITING_BGM"}:return obj
                        for v in obj.values():
                            q=find_stop(v)
                            if q:return q
                    if isinstance(obj,list):
                        for v in obj:
                            q=find_stop(v)
                            if q:return q
                    return None
                stop=find_stop(value)
                if stop:status.set(str(stop.get("prompt") or stop.get("reason") or stop["status"]))
        window.after(250,poll)
    start=ttk.Button(controls,text="制作開始",command=start_job);start.pack(side="left")
    resume=ttk.Button(controls,text="再開",command=lambda:work(lambda:resume_job(root,active["job"],assets,checkout)));resume.pack(side="left",padx=5)
    approve=ttk.Button(controls,text="表示した成果物を承認",command=approve_now);approve.pack(side="left",padx=5)
    background=ttk.Button(controls,text="代替AI背景を選ぶ",command=external);background.pack(side="left",padx=5)
    bgm_buttons=[]
    for name,value in (("BGM②","2"),("BGM③","3"),("BGM④","4")):
        b=ttk.Button(controls,text=name,command=lambda v=value:user_cmd(v));b.pack(side="left",padx=2);bgm_buttons.append(b)
    intake_buttons=[w for w in row.winfo_children() if isinstance(w,ttk.Button)]
    def close():
        if active["busy"]:messagebox.showwarning("処理中","処理が停止するまで閉じないでください")
        else:window.destroy()
    window.protocol("WM_DELETE_WINDOW",close);update_buttons();poll();window.mainloop()

def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--root",default="~/.tic-v11");p.add_argument("--assets",required=True)
    p.add_argument("--checkout",default=str(Path(__file__).resolve().parents[1]))
    a=p.parse_args();launch(a.root,a.assets,a.checkout)

if __name__=="__main__":main()
