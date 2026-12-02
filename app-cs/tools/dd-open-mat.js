(function () {
  var t = document.getElementById('matSelect');
  if (t && t.classList && t.classList.contains('dd')) { t.click(); return 'opened'; }
  return 'no-dd:' + (t ? t.tagName : 'none');
})()
