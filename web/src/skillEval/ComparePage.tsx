import {useEffect,useLayoutEffect,useRef,useState} from "react";
import {Link,useSearchParams} from "react-router-dom";
import {ArtifactPreview} from "./ArtifactPreview";
import {post,request,url} from "./api";
import {ErrorBox,ScopeNotice,Status,useCopy} from "./common";
import {PromptModal} from "./ModalDialog";
import {SideBySideDiff} from "./SideBySideDiff";
import type {Comparison,ComparisonColumn,Release,Run,RunMessage} from "./types";
import "./styles.css";

interface ArtifactSelection {runId:string;path:string}
interface ComparePreviewState {left?:ArtifactSelection;right?:ArtifactSelection}
interface PublishTarget {runId:string;snapshotId:string;skillName:string}

function Inputs({runId}:{runId:string}){const c=useCopy();const [messages,setMessages]=useState<RunMessage[]|null>(null),[run,setRun]=useState<Run|null>(null),[error,setError]=useState<unknown>(null);return <details onToggle={event=>{if(event.currentTarget.open&&!messages)Promise.all([request<Run>(`/runs/${runId}`),request<{items:RunMessage[]}>(`/runs/${runId}/messages`)]).then(([r,m])=>{setRun(r);setMessages(m.items);}).catch(setError);}}><summary>{c("查看全部用户输入与附件","View all user inputs and attachments")}</summary>{run?.input_snapshot.system_startup_message&&<pre>{c("系统启动指令：","System startup instruction: ")}{run.input_snapshot.system_startup_message}</pre>}{messages?.map(message=><div key={message.id}><h4>#{message.seq} {message.kind}</h4><pre>{message.text||c("无用户提示","No user prompt")}</pre><ul>{message.attachment_refs.map(item=><li key={item.id}>{item.original_name}</li>)}</ul></div>)}<ErrorBox error={error}/></details>;}

export function ComparePage(){
  const c=useCopy();const [params,setParams]=useSearchParams();const [comparison,setComparison]=useState<Comparison|null>(null),[error,setError]=useState<unknown>(null),[diff,setDiff]=useState<{binary?:boolean;diff?:string;files?:Array<{path:string;changed:boolean}>}|null>(null);
  const [narrowCurrent,setNarrowCurrent]=useState(""),[diffKind,setDiffKind]=useState("result"),[diffTarget,setDiffTarget]=useState(""),[diffPath,setDiffPath]=useState<string|undefined>(undefined);
  const [preview,setPreview]=useState<ArtifactSelection|null>(null);
  const [comparePreview,setComparePreview]=useState<ComparePreviewState|null>(null);
  const [publishTarget,setPublishTarget]=useState<PublishTarget|null>(null);
  const [publishBusy,setPublishBusy]=useState(false);
  const [publishError,setPublishError]=useState<unknown>(null);
  const [publishStatus,setPublishStatus]=useState<string|null>(null);
  const diffRequest=useRef(0);const pending=useRef<{key:string;promise:Promise<Comparison>}|null>(null);
  const ids=params.get("runs")||"",comparisonId=params.get("comparison"),baseline=params.get("baseline")||comparison?.baseline_run_id||"";
  useEffect(()=>{let active=true;const key=comparisonId||ids;if(!key){setError(c("请从历史中选择至少两次已结束运行。","Select at least two ended runs from history."));return;}
    if(pending.current?.key!==key)pending.current={key,promise:comparisonId?request<Comparison>(`/comparisons/${comparisonId}`):post<Comparison>("/comparisons/query",{run_ids:ids.split(",").filter(Boolean),baseline_run_id:params.get("baseline")||undefined})};
    const currentPending=pending.current;
    currentPending.promise.then(result=>{if(!active)return;setComparison(result);setNarrowCurrent(current=>current||result.columns.find(column=>column.run_id!==result.baseline_run_id)?.run_id||"");if(!comparisonId){const next=new URLSearchParams(params);next.set("comparison",result.id);setParams(next,{replace:true});}}).catch(e=>{if(pending.current===currentPending)pending.current=null;if(active)setError(e);});return()=>{active=false;};
  },[comparisonId,ids]);
  const columns=comparison?[...comparison.columns].sort((a,b)=>(a.run_id===baseline?-1:b.run_id===baseline?1:0)):[];
  useLayoutEffect(()=>{diffRequest.current++;setDiff(null);setDiffPath(undefined);if(comparison&&!comparison.columns.some(column=>column.run_id===narrowCurrent&&column.run_id!==baseline))setNarrowCurrent(comparison.columns.find(column=>column.run_id!==baseline)?.run_id||"");},[baseline,comparison?.id]);
  const loadDiff=(right:string,kind="result",path?:string)=>{const revision=++diffRequest.current;setDiffKind(kind);setDiffTarget(right);setDiffPath(path);setDiff(null);request<typeof diff>(`/comparisons/${comparison!.id}/diff?${new URLSearchParams({left:baseline,right,kind,...(path?{path}:{})})}`).then(value=>{if(revision===diffRequest.current)setDiff(value);}).catch(e=>{if(revision===diffRequest.current)setError(e);});};

  const findMatchingArtifact=(column:ComparisonColumn|undefined,preferredPath:string):ArtifactSelection|undefined=>{
    const artifacts=column?.result?.artifacts.filter(item=>Boolean(item.hash))||[];
    if(!artifacts.length||!column)return undefined;
    const exact=artifacts.find(item=>item.relative_path===preferredPath);
    return {runId:column.run_id,path:(exact||artifacts[0]).relative_path};
  };

  const openSideBySidePreview=(column:ComparisonColumn,path:string)=>{
    setPreview(null);
    const isBaseline=column.run_id===baseline;
    setComparePreview(prev=>{
      if(isBaseline){
        const rightFallback=prev?.right||findMatchingArtifact(columns.find(col=>!col.missing&&col.run_id!==baseline),path);
        return {left:{runId:column.run_id,path},right:rightFallback};
      }
      const leftFallback=prev?.left||findMatchingArtifact(columns.find(col=>!col.missing&&col.run_id===baseline),path);
      return {left:leftFallback,right:{runId:column.run_id,path}};
    });
  };

  const handlePublishSnapshot=async(version:string)=>{
    if(!publishTarget)return;
    setPublishBusy(true);
    setPublishError(null);
    try{
      const created=await post<Release>(`/versions/${publishTarget.snapshotId}/publish`,{version:version.trim()});
      setPublishStatus(
        c(
          `已将快照 ${publishTarget.snapshotId.slice(0,8)} 发布为正式版 ${created.version_label}。`,
          `Published snapshot ${publishTarget.snapshotId.slice(0,8)} as release ${created.version_label}.`
        )
      );
      setPublishTarget(null);
    }catch(e){
      setPublishError(e);
    }finally{
      setPublishBusy(false);
    }
  };

  return <div className="se"><header className="se-page-header"><div><h1>{c("比较最终结果","Compare final results")}</h1><p>{c("每列是一整次已结束运行，不按对话轮次比较产物。","Each column is an ended run. Artifacts are not compared by conversation turn.")}</p></div><Link to="/skill-eval-records">{c("返回运行记录","Back to records")}</Link></header><ErrorBox error={error}/>
    {publishStatus&&<div role="status" className="se-status-banner"><span>{publishStatus}</span><button type="button" onClick={()=>setPublishStatus(null)}>{c("关闭","Dismiss")}</button></div>}
    <details className="se-limit-details"><summary>{c("评测范围与局限","Evaluation scope and limitations")}</summary><ScopeNotice/></details>
    {comparison&&<><div className="se-toolbar"><label>{c("基准运行","Baseline run")}<select value={baseline} onChange={e=>{const next=new URLSearchParams(params);next.set("baseline",e.target.value);setParams(next,{replace:true});}}>{comparison.columns.filter(column=>!column.missing).map(column=><option key={column.run_id} value={column.run_id}>{column.run_id.slice(0,8)} · {column.experiment_name}</option>)}</select></label><label className="se-narrow-picker">{c("当前对照","Current comparison")}<select value={narrowCurrent} onChange={e=>setNarrowCurrent(e.target.value)}>{comparison.columns.filter(column=>column.run_id!==baseline).map(column=><option key={column.run_id} value={column.run_id}>{column.run_id.slice(0,8)}</option>)}</select></label><span>{columns.length} {c("次运行","runs")}</span></div>
      <div className="se-comparison">{columns.map(column=><article key={column.run_id} className={`se-compare-column ${column.run_id===baseline?"se-baseline":""} ${column.run_id===narrowCurrent?"se-current":""}`}><header><strong>{column.run_id===baseline?c("基准","Baseline"):c("对照","Comparison")}</strong><Link to={`/skill-eval/runs/${column.run_id}`}>{column.run_id.slice(0,8)}</Link></header>{column.missing?<p className="se-error">{c("记录不可访问，保留此列以显示缺失。","Run unavailable. This column is retained to show the gap.")}</p>:<><h2>{column.skill_name}</h2><p>{column.experiment_name}</p><small>{column.requested_model}</small><Status value={column.status!}/>{column.partial&&<p className="se-hint">{c("部分结果","Partial result")}</p>}<h3>{c("最终回复","Final reply")}</h3><pre>{column.result?.final_reply?.text||c("回复正文未提供","Reply text unavailable")}</pre><h3>{c("最终产物","Final artifacts")}</h3><ul>{column.result?.artifacts.map(item=><li key={item.id}>{item.hash?<span className="se-artifact-actions"><button onClick={()=>{setComparePreview(null);setPreview({runId:column.run_id,path:item.relative_path});}}>{item.relative_path}</button><button type="button" onClick={()=>openSideBySidePreview(column,item.relative_path)}>{c("并排预览","Compare")}</button><a href={url(`/comparisons/${comparison.id}/artifact?${new URLSearchParams({run_id:column.run_id,path:item.relative_path})}`)}>{c("下载","Download")}</a></span>:<span>{item.relative_path} — {item.error}</span>}</li>)}</ul>{!column.result?.artifacts.length&&<p>{column.result?.complete?c("无文件产物","No file artifacts"):c("产物未能确认","Artifacts unconfirmed")}</p>}
      {column.result?.observations?.map((item,i)=><p className="se-hint" key={i}>{c("超出评测范围：","Outside scope: ")}{item.kind} {item.path}</p>)}<h3>{c("运行备注（可选）","Run note (optional)")}</h3><pre>{column.note?.text||c("暂无备注","No note")}</pre><Inputs runId={column.run_id}/>
      <div className="se-toolbar">
        {column.run_id!==baseline&&<><button onClick={()=>loadDiff(column.run_id)}>{c("回复差异","Reply diff")}</button><button onClick={()=>loadDiff(column.run_id,"skill")}>{c("Skill 文件差异","Skill file diff")}</button><button onClick={()=>loadDiff(column.run_id,"artifact")}>{c("产物文件差异","Artifact file diff")}</button></>}
        {column.snapshot_id&&<button type="button" className="primary" disabled={publishBusy} onClick={()=>{setPublishError(null);setPublishTarget({runId:column.run_id,snapshotId:column.snapshot_id!,skillName:column.skill_name||""});}}>{c("发布此快照为正式版","Publish snapshot")}</button>}
      </div></>}</article>)}</div>
      {preview&&<ArtifactPreview descriptorPath={`/comparisons/${comparison.id}/artifact-preview?${new URLSearchParams({run_id:preview.runId,path:preview.path})}`} downloadUrl={url(`/comparisons/${comparison.id}/artifact?${new URLSearchParams({run_id:preview.runId,path:preview.path})}`)} onClose={()=>setPreview(null)}/>}
      {comparePreview&&<section className="se-panel se-dual-preview"><header><h2>{c("并排产物预览","Side-by-side artifact preview")}</h2><button type="button" onClick={()=>setComparePreview(null)}>{c("关闭并排预览","Close side-by-side")}</button></header><div className="se-panel-body"><div className="se-dual-preview-grid">
        <div className="se-dual-preview-pane">
          <h3>{c("基准产物","Baseline artifact")}{comparePreview.left?` · ${comparePreview.left.runId.slice(0,8)} / ${comparePreview.left.path}`:""}</h3>
          {comparePreview.left?<ArtifactPreview descriptorPath={`/comparisons/${comparison.id}/artifact-preview?${new URLSearchParams({run_id:comparePreview.left.runId,path:comparePreview.left.path})}`} downloadUrl={url(`/comparisons/${comparison.id}/artifact?${new URLSearchParams({run_id:comparePreview.left.runId,path:comparePreview.left.path})}`)} onClose={()=>setComparePreview(prev=>prev?.right?{right:prev.right}:null)}/>:<p className="se-empty">{c("从基准列点击任意产物的“并排预览”以加载。","Click Compare on a baseline artifact to preview it here.")}</p>}
        </div>
        <div className="se-dual-preview-pane">
          <h3>{c("对照产物","Comparison artifact")}{comparePreview.right?` · ${comparePreview.right.runId.slice(0,8)} / ${comparePreview.right.path}`:""}</h3>
          {comparePreview.right?<ArtifactPreview descriptorPath={`/comparisons/${comparison.id}/artifact-preview?${new URLSearchParams({run_id:comparePreview.right.runId,path:comparePreview.right.path})}`} downloadUrl={url(`/comparisons/${comparison.id}/artifact?${new URLSearchParams({run_id:comparePreview.right.runId,path:comparePreview.right.path})}`)} onClose={()=>setComparePreview(prev=>prev?.left?{left:prev.left}:null)}/>:<p className="se-empty">{c("从对照列点击任意产物的“并排预览”以加载。","Click Compare on a comparison artifact to preview it here.")}</p>}
        </div>
      </div></div></section>}
      {diff&&<section className="se-panel se-diff-panel"><header><h2>{c("差异详情","Difference details")}{diffPath?` · ${diffPath}`:""}</h2><button onClick={()=>setDiff(null)}>{c("关闭","Close")}</button></header><div className="se-panel-body">{diff.binary?<p>{c("二进制文件不展示文本差异。","Binary files do not have a text diff.")}</p>:diff.files?<ul>{diff.files.map(file=><li key={file.path}><button onClick={()=>loadDiff(diffTarget,diffKind,file.path)}>{file.path}</button> {file.changed?c("有变化","Changed"):c("内容相同","Same content")}</li>)}</ul>:<SideBySideDiff unifiedDiff={diff.diff??""} leftTitle={`${c("基准","Baseline")} (${baseline.slice(0,8)})`} rightTitle={`${c("对照","Comparison")} (${diffTarget.slice(0,8)})`} filename={diffPath} emptyMessage={c("没有文本差异","No text difference")}/>}</div></section>}
    </>}
    <PromptModal
      open={publishTarget!==null}
      title={c("发布快照为正式版","Publish snapshot as release")}
      message={c(
        `将运行 ${publishTarget?.runId.slice(0,8)||""} 使用的不可变快照发布为新的正式版本（原版本保持不变）。`,
        `Publish the immutable snapshot from run ${publishTarget?.runId.slice(0,8)||""} as a new release (existing versions remain unchanged).`
      )}
      label={c("新版本号","New version")}
      placeholder="1.0.0"
      confirmLabel={c("确认发布","Publish")}
      busy={publishBusy}
      error={publishError}
      validate={value=>{const trimmed=value.trim();if(!trimmed)return c("请输入版本号","Version is required");if(trimmed.length>200)return c("版本号不能超过 200 个字符","Version must be at most 200 characters");return null;}}
      onConfirm={value=>void handlePublishSnapshot(value)}
      onCancel={()=>{if(!publishBusy){setPublishTarget(null);setPublishError(null);}}}
    />
  </div>;
}
