const {JSDOM}=require("jsdom");const fs=require("fs");
const dir=require("path").join(__dirname,"..","static")+"/"; // volitelné: npm i jsdom && node tests/frontend_test.js
const dom=new JSDOM(fs.readFileSync(dir+"index.html","utf8"),{runScripts:"outside-only",url:"http://x/"});
const w=dom.window; const bodies=[];
const A={nesbo:{name:"Jo Nesbø",qid:"Q202693",top_work:"norský spisovatel"},capek:{name:"Karel Čapek",qid:"Q155855"}};
w.fetch=async(u,o)=>{ if(u.startsWith("https://openlibrary.org/search.json")){return {ok:true,json:async()=>({docs:[{},{cover_i:42}]})}}
  if(u.startsWith("api/autori")){const q=decodeURIComponent(u.split("q=")[1]);return {ok:true,json:async()=>({authors:[q.includes("nes")?A.nesbo:A.capek]})}}
  bodies.push(JSON.parse(o.body)); return {ok:true,json:async()=>({mode:"autor",autor:JSON.parse(o.body).autor,books:[{id:"x"+bodies.length,title:"T"+bodies.length,authors:[JSON.parse(o.body).autor],reasons:[],dbk_link:"#",source:"W",covers:["a.jpg","b.jpg"]}],notes:[]})}};
w.HTMLElement.prototype.scrollIntoView=()=>{};
w.eval(fs.readFileSync(dir+"app.js","utf8"));
const f=w.document.getElementById("dotaznik"); const i=f.querySelector("[name=autor]");
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const pick=async(txt)=>{i.value=txt;i.dispatchEvent(new w.Event("input"));await sleep(400);const li=w.document.querySelector("#naseptavac li");li.dispatchEvent(new w.MouseEvent("mousedown",{cancelable:true}));await sleep(50);};
(async()=>{
 await pick("nesbo"); w.document.querySelector('[data-v="jeho"]').click();
 f.dispatchEvent(new w.Event("submit",{cancelable:true})); await sleep(50);
 console.log("1:",bodies.at(-1).autor,bodies.at(-1).autor_qid,bodies.at(-1).autor_rezim, w.document.getElementById("nadpis").textContent);
 await pick("capek"); await sleep(50);
 console.log("2 (auto):",bodies.length,bodies.at(-1).autor,bodies.at(-1).autor_qid, w.document.getElementById("nadpis").textContent);
 const img=w.document.querySelector(".kniha img"); img.onerror(); console.log("cover fallback:", img.src);
 img.onerror(); console.log("cover dohledání:", img.src);
 if(!img.src.includes("api/obalka?t=T2&a=Karel")) {console.log("FAIL");process.exit(1)}
 img.onerror(); if(w.document.querySelector(".kniha img")||!w.document.querySelector(".kniha .nocover")) {console.log("FAIL nocover");process.exit(1)}
 if(bodies.length!==2||bodies[1].autor_qid!=="Q155855") {console.log("FAIL");process.exit(1)} console.log("OK");
})();
