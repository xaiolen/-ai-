/* 苹果风微交互：只在需要时挂 will-change，避免常驻合成层 */
(function(){
  if (window.__apMotion) return; window.__apMotion = true;
  var sel = '.card,.kpi,.tile,.panel';
  document.querySelectorAll(sel).forEach(function(el){
    el.addEventListener('pointerenter', function(){ el.style.willChange = 'transform'; }, {passive:true});
    el.addEventListener('pointerleave', function(){ el.style.willChange = 'auto'; }, {passive:true});
  });
})();