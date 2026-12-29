"""Verify Visitor Atlas projection, real stage ordering and multi-page selection with Node."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_archive_sessions(tmp_path):
    if not shutil.which("node"):
        pytest.skip("Node is required for the dashboard JavaScript checks")
    shell = (Path(__file__).parent / "templates/page_shell.html").read_text(encoding="utf8")
    source = shell[shell.index("function archiveSeed"):shell.index("async function initVisitors")]
    path = tmp_path / "archive.js"
    path.write_text(source + r"""
const assert = require('node:assert/strict');
const ctx = new Proxy({}, {get: (_,k) => k==='createRadialGradient'||k==='createLinearGradient'
  ? ()=>({addColorStop(){}}) : k==='measureText' ? ()=>({width:90}) : ()=>{}});
const canvas = {width:520,height:600,getContext:()=>ctx};
assert.notEqual(archiveSeed('vis_a'),archiveSeed('vis_b'));
assert.equal(archiveTier({decisions:[{tier:'T1'},{tier:'T2'}]}),'T2');
assert.equal(archiveTier({stages:{S1:'T1',S3:'T2'}}),'T2');
assert.equal(archiveTier({}),'Unknown');
for(const count of [1,2,3,4,5,6,12,31,100,500]){
  for(let i=0;i<count;i++){
    const {start,end}=archivePage(count,i);
    assert(start<=i && i<end && end<=count && end-start<=5);
    if(i>5 && i!==count-1) continue;
    const nodes=Array.from({length:end-start},(_,j)=>({index:start+j,tier:'T1'}));
    const plates=archivePaint(canvas,123,nodes,i);
    assert.equal(plates.length,nodes.length);
    assert.equal(plates.at(-1).index,i);
    for(const p of plates){
      for(const dx of [-p.w/2,p.w/2]){
        assert(Math.abs(p.x+dx+p.lean*p.h)<350);
        assert(Math.abs(p.y+p.skew*dx-p.h)<320);
      }
      // Each plate has an exposed clickable area, including behind the lifted one.
      let found=false;
      for(let y=-300;y<150&&!found;y+=8)
        for(let x=-330;x<330&&!found;x+=8) found=archiveHit(plates,x,y)?.index===p.index;
      assert(found);
    }
    const active=plates.at(-1);
    assert.equal(archiveHit(plates,active.x+active.lean*active.h/2,active.y-active.h/2).index,i);
    assert.equal(archiveHit(plates,0,310),undefined);
    const mid=archivePaint(canvas,123,nodes,i,.5);
    assert.equal(mid.at(-1).lift,.5);
  }
}
""", encoding="utf8")
    subprocess.run(["node", str(path)], check=True)


def test_triple_preview(tmp_path):
    """Display copies must be isolated from the log and source measurements."""
    if not shutil.which("node"):
        pytest.skip("Node is required for the dashboard JavaScript checks")
    shell = (Path(__file__).parent / "templates/page_shell.html").read_text(encoding="utf8")
    source = shell[shell.index("function atlasSample"):shell.index("async function initSession")] + shell[shell.index("function archiveSeed"):shell.index("function archivePage")]
    path = tmp_path / "triple.js"
    path.write_text(source + r"""
const assert = require('node:assert/strict');
const rows=Array.from({length:4},(_,i)=>({visitor_id:'vis_'+i,session_id:'ses_'+i,
  decisions:[{stage:'S5',tier:'T1',score:.3},{stage:'S5',tier:'T2',latency_ms:3}],
  reached_t2:true,returning_visitor:false}));
const original=JSON.stringify(rows);
const out=atlasSample(rows);
const counts=new Map();
for(const row of out){
  const seen=counts.get(row.visitor_id)||0;
  assert.equal(row.returning_visitor,seen>0);
  counts.set(row.visitor_id,seen+1);
}
assert.deepEqual([...counts.values()],[5,4,3,2,5,4,3,1,5,4,2,1]);
assert.equal(out.length,39);
assert.equal(new Set(out.map(s=>s.session_id)).size,out.length);
assert.equal(JSON.stringify(rows),original);
assert.deepEqual(atlasSample([]),[]);
for(const s of out.slice(4)){
  assert(s.syntheticCopy);
  assert.deepEqual(s.decisions.map(d=>d.tier),['T1','T2']);
  assert(s.decisions.every(d=>d.provenance==='SYNTHETIC' && d.session_id===s.session_id &&
    d.visitor_id===s.visitor_id && d.score===undefined && d.latency_ms===undefined));
}
const location={search:'',hostname:'127.0.0.1'};
const storage=new Map();
const localStorage={setItem:(k,v)=>storage.set(k,v),getItem:k=>storage.get(k)};
const lab=rows.map(s=>({...s,decisions:[{provenance:'LAB'}]}));
assert(atlasMode(lab));
assert(!atlasMode(rows));
location.hostname='example.org';
assert(!atlasMode(lab));
location.hostname='localhost';
location.search='?demo=off';
assert(!atlasMode(lab));
location.search='';
assert(!atlasMode(lab));
location.search='?demo=triple';
assert(atlasMode(lab));
location.search='';
atlasDemoActive=atlasMode(lab);
assert(atlasDemoActive);
assert.equal(atlasLink('/session',out[4].session_id),'/session?id='+out[4].session_id+'&demo=triple');
atlasDemoActive=false;
assert.equal(atlasLink('/visitors','vis_1'),'/visitors?id=vis_1&demo=off');
assert.deepEqual(atlasSample(rows),out);
// Both routes use the same preference, including after a reload without a query.
function setBanner() {}
function setStatus() {}
function el() { return {style:{},append(){}}; }
const view=()=>atlasView({sessions:lab},el(),'').sessions.length;
assert.equal(view(),39);
location.search='?demo=off';
assert.equal(view(),4);
location.search='';
assert.equal(view(),4);
location.search='?demo=triple';
assert.equal(view(),39);
location.search='';
assert.equal(view(),39);
rows[1].visitor_id=rows[0].visitor_id;
assert.equal(new Set(atlasSample(rows).map(s=>s.visitor_id)).size,9);
""", encoding="utf8")
    subprocess.run(["node", str(path)], check=True)
