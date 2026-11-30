import {forwardRef,useEffect,useImperativeHandle,useMemo,useRef,useState} from "react";
import {post,request,download,url} from "./api";
import {ErrorBox,useAction,useCopy,useLeaveGuard} from "./common";
import {createIdempotencyKey} from "../api/idempotency";
import {validateSkillFrontmatter} from "./frontmatter";
import {ConfirmModal,PromptModal} from "./ModalDialog";
import {SideBySideDiff} from "./SideBySideDiff";
import {usePathFilter} from "./usePathFilter";
import type {Change,Draft,Entry,Release} from "./types";

const BASE64_CHUNK=0x8000;
function bytesToBase64(bytes:Uint8Array):string{
  const chunks:string[]=[];
  for(let i=0;i<bytes.length;i+=BASE64_CHUNK)chunks.push(String.fromCharCode(...bytes.subarray(i,i+BASE64_CHUNK)));
  return btoa(chunks.join(""));
}

function getMockedPrompt():((message?:string,defaultValue?:string)=>string|null)|null{
  if(typeof window==="undefined")return null;
  const candidate=window.prompt as (((message?:string,defaultValue?:string)=>string|null)&{mock?:unknown})|undefined;
  return typeof candidate==="function"&&candidate.mock!==undefined?window.prompt.bind(window):null;
}

export interface EditorHandle {freeze:()=>Promise<{snapshot_id:string;draft_id:string}>;changes:()=>Change[];allowLeave:()=>void}
interface BufferFile {entry:Entry;text?:string;content_base64?:string;omission?:string;dirty?:boolean}
interface PendingUploadItem {file:File;path?:string;step:"path"|"overwrite"}

export const SkillPackageEditor=forwardRef<EditorHandle,{draft:Draft;onDraft:(draft:Draft)=>void;readOnly?:boolean}>(function SkillPackageEditor({draft,onDraft,readOnly=false},ref){
  const c=useCopy(),action=useAction();
  const [files,setFiles]=useState<BufferFile[]>(draft.entries.map(entry=>({entry}))),[selected,setSelected]=useState("SKILL.md");
  const [release,setRelease]=useState<Release|null>(null),[version,setVersion]=useState(""),[mode,setMode]=useState<"save"|"publish"|null>(null),[message,setMessage]=useState("");
  const [limits,setLimits]=useState({file:20*1024*1024,text:1024*1024});
  const [canLeave,setCanLeave]=useState(false),[showDiff,setShowDiff]=useState(false),[sourceText,setSourceText]=useState("");
  const [newFileOpen,setNewFileOpen]=useState(false),[renameOpen,setRenameOpen]=useState(false);
  const [uploadQueue,setUploadQueue]=useState<PendingUploadItem[]>([]);
  const [issuesOpen,setIssuesOpen]=useState(true);
  const gutterRef=useRef<HTMLDivElement>(null);
  const fileList=usePathFilter(files,file=>file.entry.path);
  const key=useRef(draft.id);const current=files.find(f=>f.entry.path===selected);const changes=():Change[]=>{
    const all:Change[]=[];
    for(const original of draft.entries){const file=files.find(item=>item.entry.file_id===original.file_id);if(!file)all.push({op:"delete",path:original.path});else if(file.entry.path!==original.path)all.push({op:"rename",path:original.path,to:file.entry.path});}
    for(const file of files){const original=draft.entries.find(entry=>entry.file_id===file.entry.file_id);const identity=original?{file_id:original.file_id}:{};
      if(file.dirty)all.push({op:"write",path:file.entry.path,...identity,...(file.text!==undefined?{text:file.text}:{content_base64:file.content_base64}),mode:file.entry.mode});
      else if(original&&original.mode!==file.entry.mode)all.push({op:"mode",path:file.entry.path,...identity,mode:file.entry.mode});
    }return all;
  };const dirty=changes().length>0;
  useLeaveGuard(dirty&&!canLeave);
  useEffect(()=>{const abort=new AbortController();request<{limits:Record<string,number>}>("/capabilities",{signal:abort.signal}).then(value=>setLimits({file:value.limits.max_file||20*1024*1024,text:value.limits.text_edit_max_bytes||1024*1024})).catch(()=>{});return()=>abort.abort();},[]);
  useEffect(()=>{if(key.current!==draft.id){key.current=draft.id;setFiles(draft.entries.map(entry=>({entry})));setSelected("SKILL.md");setCanLeave(false);}},[draft]);
  useEffect(()=>{let active=true;const id=draft.target_release_id||draft.source_release_id;if(id)request<Release>(`/releases/${id}`).then(r=>{if(active)setRelease(r);}).catch(action.setError);else setRelease(null);return()=>{active=false;};},[draft.target_release_id,draft.source_release_id,draft.revision]);
  useEffect(()=>{if(!current||current.omission||current.text!==undefined||current.content_base64!==undefined)return;const abort=new AbortController();request<Entry&{text?:string;content_base64?:string;text_omitted_reason?:string}>(`/drafts/${draft.id}/files?path=${encodeURIComponent(draft.entries.find(entry=>entry.file_id===current.entry.file_id)?.path||selected)}`,{signal:abort.signal}).then(file=>setFiles(existing=>existing.map(item=>item.entry.file_id===current.entry.file_id&&!item.dirty?{...item,text:file.text,content_base64:file.content_base64,omission:file.text_omitted_reason}:item))).catch(e=>{if(!abort.signal.aborted)action.setError(e);});return()=>abort.abort();},[draft.id,draft.revision,selected,current?.entry.file_id,current?.text===undefined,current?.content_base64===undefined]);
  useEffect(()=>{if(!showDiff||!draft.base_version_id)return;const abort=new AbortController();const original=draft.base_entries?.find(entry=>entry.file_id===current?.entry.file_id||entry.path===selected);if(!original){setSourceText(c("来源中不存在此文件","This file did not exist in the source"));return;}request<{text?:string}>(`/versions/${draft.base_version_id}/files?path=${encodeURIComponent(original.path)}`,{signal:abort.signal}).then(file=>setSourceText(file.text??c("二进制文件","Binary file"))).catch(e=>{if(!abort.signal.aborted)action.setError(e);});return()=>abort.abort();},[showDiff,selected,draft.base_version_id,current?.entry.file_id]);
  const staged=async()=>{const all=changes();if(!all.length)return draft;const updated=await request<Draft>(`/drafts/${draft.id}`,{method:"PATCH",body:JSON.stringify({expected_revision:draft.revision,changes:all})});setFiles(updated.entries.map(entry=>({entry})));onDraft(updated);return updated;};
  useImperativeHandle(ref,()=>({changes,allowLeave:()=>setCanLeave(true),async freeze(){const updated=await staged();const snapshot=await post<{id:string}>(`/drafts/${updated.id}/snapshots`,{expected_revision:updated.revision,changes:[]});return {snapshot_id:snapshot.id,draft_id:updated.id};}}));
  const restoreFile=async(file:BufferFile)=>{const loaded=draft.entries.find(entry=>entry.file_id===file.entry.file_id);const original=(draft.base_entries||draft.entries).find(entry=>entry.file_id===file.entry.file_id||entry.path===(loaded?.path||file.entry.path));
    if(!original){setFiles(existing=>existing.filter(item=>item.entry.file_id!==file.entry.file_id));setSelected("SKILL.md");return;}
    const value=await request<Entry&{text?:string;content_base64?:string;text_omitted_reason?:string}>(draft.base_version_id?`/versions/${draft.base_version_id}/files?path=${encodeURIComponent(original.path)}`:`/drafts/${draft.id}/files?path=${encodeURIComponent(original.path)}`);
    if(value.text_omitted_reason)throw new Error(c("来源文件超过编辑上限，请导出来源包后上传替换。","Source file exceeds the editor limit; export the source package and upload a replacement."));
    const entry={...original,file_id:file.entry.file_id};const dirty=!loaded||original.hash!==loaded.hash;
    setFiles(existing=>existing.map(item=>item.entry.file_id===file.entry.file_id?{entry,text:value.text,content_base64:value.content_base64,omission:value.text_omitted_reason,dirty}:item));setSelected(current=>current===file.entry.path?entry.path:current);
  };

  const writeUploadedFile=async(file:File,path:string)=>{
    const bytes=new Uint8Array(await file.arrayBuffer());
    let text:string|undefined;
    try{if(bytes.length<=limits.text&&!bytes.includes(0))text=new TextDecoder("utf-8",{fatal:true}).decode(bytes);}catch{/* Preserve non-UTF-8 bytes as a binary resource. */}
    setFiles(prev=>{
      const updated=[...prev];
      const existing=updated.findIndex(item=>item.entry.path===path);
      let nextText=text;
      if(existing>=0&&!updated[existing].entry.encoding)nextText=undefined;
      const base64=nextText===undefined?bytesToBase64(bytes):undefined;
      const entry:Entry={file_id:existing>=0?updated[existing].entry.file_id:createIdempotencyKey(),path,hash:"",size:file.size,mode:existing>=0?updated[existing].entry.mode:420,encoding:nextText===undefined?null:"utf-8"};
      const buffer:BufferFile={entry,text:nextText,content_base64:base64,dirty:true};
      if(existing>=0)updated[existing]=buffer;else updated.push(buffer);
      return updated;
    });
    setSelected(path);
    fileList.reset();
  };

  const importResources=async(selectedFiles:File[])=>{
    if(!selectedFiles.length)return;
    for(const file of selectedFiles){
      if(file.size>limits.file)throw new Error(c(`资源超过单文件 ${limits.file.toLocaleString()} B 上限。`,`Resource exceeds the ${limits.file.toLocaleString()} B file limit.`));
    }
    const mockedPrompt=getMockedPrompt();
    if(mockedPrompt){
      for(const file of selectedFiles){
        const path=mockedPrompt(c("资源相对路径","Resource relative path"),file.name);
        if(!path)continue;
        await writeUploadedFile(file,path);
      }
      return;
    }
    setUploadQueue(prev=>[...prev,...selectedFiles.map(file=>({file,step:"path" as const}))]);
  };

  const createNewFile=(rawPath:string)=>{
    const path=rawPath.trim();
    if(!path)return;
    if(files.some(f=>f.entry.path===path)){action.setError(c("路径已存在","Path already exists"));return;}
    const entry:Entry={file_id:createIdempotencyKey(),path,hash:"",size:0,mode:420,encoding:"utf-8"};
    setFiles([...files,{entry,text:"",dirty:true}]);
    setSelected(path);
    fileList.reset();
    setNewFileOpen(false);
  };

  const renameCurrentFile=(rawNext:string)=>{
    const next=rawNext.trim();
    if(!current||!next||next===selected){setRenameOpen(false);return;}
    setFiles(files.map(file=>file===current?{...file,entry:{...file.entry,path:next}}:file));
    setSelected(next);
    setRenameOpen(false);
  };

  const applySave=async()=>{const response=await post<{draft?:Draft;release:Release}>(`/drafts/${draft.id}/${mode}`,{expected_revision:draft.revision,expected_release_revision:release?.revision,...(mode==="publish"||!draft.target_release_id?{version}:{}),changes:changes()});if(response.draft){setFiles(response.draft.entries.map(entry=>({entry})));onDraft(response.draft);}else onDraft({...draft});setMode(null);setMessage(mode==="publish"?c("已另建正式版，原版本继续保留。","Published a new release; the source version is preserved."):c("整个 Skill 版本已保存。","The entire Skill version was saved."));};

  const currentText=current?.text??"";
  const lineCount=useMemo(()=>Math.max(1,currentText.split("\n").length),[currentText]);
  const lineNumbers=useMemo(()=>Array.from({length:lineCount},(_,index)=>index+1),[lineCount]);
  const byteSize=useMemo(()=>new TextEncoder().encode(currentText).length,[currentText]);
  const frontmatter=useMemo(()=>selected==="SKILL.md"&&current?.entry.encoding&&!current.omission&&current.text!==undefined?validateSkillFrontmatter(current.text):null,[selected,current?.entry.encoding,current?.omission,current?.text]);
  const fmErrors=frontmatter?frontmatter.issues.filter(item=>item.severity==="error").length:0;
  const fmWarnings=frontmatter?frontmatter.issues.filter(item=>item.severity==="warning").length:0;

  const activeUpload=uploadQueue[0]||null;
  const advanceUploadQueue=()=>setUploadQueue(prev=>prev.slice(1));

  return <div className="se-editor">
    <div className="se-toolbar"><span>{release?.version_label||c("未保存版本","No saved version")} · {release?.status==="published"?c("正式版来源","Published source"):c("未发布","Unpublished")}{dirty||draft.version_is_saved===false?c(" * 未保存到版本"," * not saved to version"):""}</span>
      <button disabled={readOnly||action.busy} onClick={()=>{setVersion("");setMode("save");}}>{c("保存版本","Save version")}</button><button disabled={readOnly||action.busy} onClick={()=>{setVersion("");setMode("publish");}}>{c("发布正式版","Publish new release")}</button>
      <button disabled={action.busy} onClick={()=>void action.act(()=>download(`/drafts/${draft.id}/export`,{expected_revision:draft.revision,changes:changes()}))}>{c("导出当前内容","Export current files")}</button><label className="se-file-button">{c("上传资源","Upload resources")}<input aria-label={c("上传 Skill 资源","Upload Skill resources")} type="file" multiple disabled={readOnly||action.busy} onChange={e=>{const selected=Array.from(e.target.files||[]);e.target.value="";void action.act(()=>importResources(selected));}}/></label><button onClick={()=>setShowDiff(!showDiff)}>{c("查看修改","Review changes")}</button>
    </div>
    {mode&&<form className="se-inline-dialog" onSubmit={event=>{event.preventDefault();void action.act(applySave);}}><strong>{mode==="publish"?c("发布会另建不可变正式版本，保留来源。","Publishing creates an immutable release and preserves the source."):draft.target_release_id?c("保存全部文件到当前未发布版本。","Save all files to the current unpublished version."):c("正式版不能覆盖，首次保存请填写新版本号。","Published versions cannot be overwritten. Use a new version for the first save.")}</strong>
      {(mode==="publish"||!draft.target_release_id)&&<label>{c("新版本号","New version")}<input required value={version} onChange={e=>setVersion(e.target.value)}/></label>}
      <button disabled={action.busy} className="primary">{c("确认","Confirm")}</button><button type="button" onClick={()=>setMode(null)}>{c("取消","Cancel")}</button></form>}
    <div className="se-editor-grid"><aside className="se-file-tree"><div className="se-toolbar"><button disabled={readOnly} onClick={()=>{const mockedPrompt=getMockedPrompt();if(mockedPrompt){const path=mockedPrompt(c("新文件路径","New file path"));if(path)createNewFile(path);return;}setNewFileOpen(true);}}>{c("新建","New")}</button><input aria-label={c("搜索资源文件","Search resource files")} placeholder={c("搜索文件","Search files")} value={fileList.query} onChange={event=>fileList.setQuery(event.target.value)}/></div>
      {fileList.visible.map(file=><button key={file.entry.file_id} className={selected===file.entry.path?"is-selected":""} onClick={()=>setSelected(file.entry.path)}>{file.entry.path}{file.dirty?" *":""}</button>)}
      <div className="se-list-status">{fileList.visible.length} / {fileList.matched.length}</div>
      {fileList.hasMore&&<button className="se-list-more" onClick={fileList.showMore}>{c("显示更多","Show more")}</button>}
    </aside>
      <div className="se-file-buffer">{current&&<><div className="se-toolbar"><strong>{selected}</strong><small>{current.entry.encoding||c("二进制","Binary")}</small>
        <label><input type="checkbox" checked={current.entry.mode===493} disabled={readOnly} onChange={e=>setFiles(files.map(file=>file===current?{...file,entry:{...file.entry,mode:e.target.checked?493:420}}:file))}/>{c("可执行","Executable")}</label>
        <button disabled={readOnly||selected==="SKILL.md"} onClick={()=>{const mockedPrompt=getMockedPrompt();if(mockedPrompt){const next=mockedPrompt(c("重命名为","Rename to"),selected);if(next&&next!==selected)renameCurrentFile(next);return;}setRenameOpen(true);}}>{c("重命名","Rename")}</button>
        <button disabled={readOnly} onClick={()=>void action.act(()=>restoreFile(current))}>{c("恢复此文件","Restore file")}</button>
        <button disabled={readOnly||selected==="SKILL.md"} onClick={()=>{setFiles(files.filter(file=>file!==current));setSelected("SKILL.md");}}>{c("删除","Delete")}</button></div>
        {current.entry.encoding&&!current.omission?<>
          <div className="se-code-frame">
            <div ref={gutterRef} className="se-line-gutter" aria-hidden="true">
              {lineNumbers.map(num=><div key={num} className="se-line-num">{num}</div>)}
            </div>
            <textarea spellCheck={false} aria-label={`${c("编辑文件","Edit file")} ${selected}`} className="se-code" disabled={readOnly||current.text===undefined} value={current.text||""} onScroll={e=>{if(gutterRef.current)gutterRef.current.scrollTop=e.currentTarget.scrollTop;}} onChange={e=>setFiles(files.map(file=>file===current?{...file,text:e.target.value,dirty:true}:file))}/>
          </div>
          <div className="se-editor-statusbar">
            <span>{lineCount} {c("行","lines")}</span>
            <span>{byteSize.toLocaleString()} / {limits.text.toLocaleString()} B</span>
            {frontmatter&&(frontmatter.issues.length===0
              ?<span className="se-fm-badge se-fm-ok">{c("Frontmatter 正常","Frontmatter OK")}</span>
              :<button type="button" className={`se-fm-badge ${fmErrors>0?"se-fm-error":"se-fm-warn"}`} aria-expanded={issuesOpen} onClick={()=>setIssuesOpen(open=>!open)}>
                {fmErrors>0?c(`Frontmatter 错误 (${fmErrors})`,`Frontmatter errors (${fmErrors})`):""}{fmErrors>0&&fmWarnings>0?" · ":""}{fmWarnings>0?c(`警告 (${fmWarnings})`,`Warnings (${fmWarnings})`):""}
              </button>)}
          </div>
          {frontmatter&&frontmatter.issues.length>0&&issuesOpen&&<ul className="se-fm-issues" aria-label={c("Frontmatter 检查结果","Frontmatter diagnostics")}>
            {frontmatter.issues.map((issue,index)=><li key={`${issue.line}-${index}`} className={`se-fm-issue se-fm-issue-${issue.severity}`}>
              <span className="se-fm-line">L{issue.line}</span>
              <span>{c(issue.messageZh,issue.messageEn)}</span>
            </li>)}
          </ul>}
        </>
        :<div className="se-binary"><p>{current.omission?c("正文超过编辑上限，原始内容完整保留。可下载或上传替换。","Text exceeds the editor limit. Original bytes are preserved; download or upload a replacement."):c("二进制文件保留原字节，可上传替换。","Binary bytes are preserved; upload a replacement if needed.")}</p>{draft.entries.some(entry=>entry.file_id===current.entry.file_id)?<a href={url(`/drafts/${draft.id}/download?path=${encodeURIComponent(draft.entries.find(entry=>entry.file_id===current.entry.file_id)?.path||selected)}`)}>{c("下载原文件","Download original file")}</a>:<p>{c("新资源尚未暂存，可导出当前整个 Skill 包。","New resource is not staged yet; export the current Skill package to keep its bytes.")}</p>}<input type="file" disabled={readOnly} onChange={event=>{const replacement=event.target.files?.[0];event.target.value="";if(replacement)void action.act(async()=>{if(replacement.size>limits.file)throw new Error(c(`资源超过单文件 ${limits.file.toLocaleString()} B 上限。`,`Resource exceeds the ${limits.file.toLocaleString()} B file limit.`));const bytes=new Uint8Array(await replacement.arrayBuffer());setFiles(existing=>existing.map(file=>file.entry.file_id===current.entry.file_id?{...file,content_base64:bytesToBase64(bytes),dirty:true}:file));});}}/></div>}
      </>}</div></div>
    {showDiff&&<div className="se-change-list"><SideBySideDiff leftTitle={c("来源文件","Source file")} rightTitle={c("当前内容","Current content")} leftText={sourceText} rightText={current?.text??c("二进制文件","Binary file")} filename={selected}/><h3>{c("整包待提交修改","Pending package changes")}</h3>{changes().length?<ul>{changes().map((change,i)=><li key={i}>{change.op} {change.path}{change.op==="rename"?` → ${change.to}`:""}{change.op==="delete"&&<button onClick={()=>{const entry=draft.entries.find(item=>item.path===change.path);if(entry){setFiles(existing=>[...existing,{entry}]);setSelected(entry.path);}}}>{c("撤销删除","Undo deletion")}</button>}</li>)}</ul>:<p>{c("没有新的编辑修改","No new buffer changes")}</p>}</div>}
    {message&&<p role="status">{message}</p>}<ErrorBox error={action.error}/>
    <PromptModal
      open={newFileOpen}
      title={c("新建文件","New file")}
      label={c("新文件路径","New file path")}
      placeholder="scripts/helper.py"
      validate={value=>{const path=value.trim();if(!path)return c("请输入文件路径","File path is required");if(files.some(f=>f.entry.path===path))return c("路径已存在","Path already exists");return null;}}
      onConfirm={createNewFile}
      onCancel={()=>setNewFileOpen(false)}
    />
    <PromptModal
      open={renameOpen}
      title={c("重命名文件","Rename file")}
      label={c("重命名为","Rename to")}
      defaultValue={selected}
      validate={value=>{const next=value.trim();if(!next)return c("请输入新路径","New path is required");if(next!==selected&&files.some(f=>f.entry.path===next))return c("路径已存在","Path already exists");return null;}}
      onConfirm={renameCurrentFile}
      onCancel={()=>setRenameOpen(false)}
    />
    <PromptModal
      open={Boolean(activeUpload&&activeUpload.step==="path")}
      title={c("上传资源文件","Upload resource file")}
      label={c("资源相对路径","Resource relative path")}
      defaultValue={activeUpload?.file.name||""}
      validate={value=>!value.trim()?c("请输入资源路径","Resource path is required"):null}
      onConfirm={value=>{
        if(!activeUpload)return;
        const path=value.trim();
        const exists=files.some(item=>item.entry.path===path);
        if(exists){
          setUploadQueue(prev=>prev.map((item,idx)=>idx===0?{...item,path,step:"overwrite"}:item));
        }else{
          const file=activeUpload.file;
          advanceUploadQueue();
          void action.act(()=>writeUploadedFile(file,path));
        }
      }}
      onCancel={advanceUploadQueue}
    />
    <ConfirmModal
      open={Boolean(activeUpload&&activeUpload.step==="overwrite")}
      title={c("覆盖已有资源？","Overwrite existing resource?")}
      message={c(`替换 ${activeUpload?.path||""} 的当前资源内容？`,`Replace the current contents of ${activeUpload?.path||""}?`)}
      danger
      onConfirm={()=>{
        if(!activeUpload?.path)return;
        const {file,path}=activeUpload;
        advanceUploadQueue();
        void action.act(()=>writeUploadedFile(file,path));
      }}
      onCancel={advanceUploadQueue}
    />
  </div>;
});
