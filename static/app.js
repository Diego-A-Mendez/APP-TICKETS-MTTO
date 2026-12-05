/* Cronometros en vivo (sin sonido). Cada .tmr trae data-s = segundos transcurridos al renderizar. */
(function(){
  var t0=Date.now();
  window.tkReset=function(){t0=Date.now()};
  function fmt(s){s=Math.max(0,Math.floor(s));var h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
    return (h?h+":"+String(m).padStart(2,"0"):m)+":"+String(x).padStart(2,"0")}
  function tick(){
    var d=(Date.now()-t0)/1000;
    document.querySelectorAll(".tmr").forEach(function(el){
      var s=(parseFloat(el.dataset.s)||0)+d;el.textContent=fmt(s);
      var card=el.closest("[data-meta]");
      if(card){var m=s/60,meta=parseFloat(card.dataset.meta),rojo=parseFloat(card.dataset.rojo);
        card.classList.remove("lv-ok","lv-amb","lv-rojo");
        card.classList.add(m<=meta?"lv-ok":(m<=rojo?"lv-amb":"lv-rojo"))}
    });
  }
  setInterval(tick,1000);tick();
  /* Panel de mantenimiento: se refresca solo cada 8 s, sin recargar la pagina */
  var cols=document.getElementById("cols");
  if(cols){setInterval(function(){
    if(document.hidden)return;
    fetch(cols.dataset.url,{cache:"no-store"}).then(function(r){return r.ok?r.text():null}).then(function(h){
      if(h){cols.innerHTML=h;tkReset();tick()}}).catch(function(){})},8000)}
})();
