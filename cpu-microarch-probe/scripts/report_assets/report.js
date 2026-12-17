const tip = document.querySelector("#tipbox");
for (const point of document.querySelectorAll("[data-tip]")) {
  function show(e) {
    const r=point.getBoundingClientRect();
    tip.textContent=point.dataset.tip;
    tip.hidden=false;
    tip.style.left=Math.max(0,Math.min(innerWidth-tip.offsetWidth-10,(e.clientX||r.x)+10))+"px";
    tip.style.top=Math.max(0,(e.clientY||r.y)-tip.offsetHeight-12)+"px";
  }
  point.onpointermove=show;
  point.onfocus=show;
  point.onblur=point.onpointerleave=()=>{tip.hidden=true};
}
for (const btn of document.querySelectorAll("button[data-save]")) {
  btn.onclick=()=>{
    const svg=btn.parentElement.querySelector("svg");
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(svg)],{type:"image/svg+xml"}));
    a.download=btn.dataset.save+".svg";
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),3000);
  };
}
