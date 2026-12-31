// The only script in the app: sends one question to /api/ask and shows the answer as text.
(function () {
  var form = document.getElementById('ask-form');
  if (!form) return;
  var q = document.getElementById('ask-q'), btn = document.getElementById('ask-btn');
  var wait = document.getElementById('ask-wait'), secs = document.getElementById('ask-secs');
  var err = document.getElementById('ask-error'), out = document.getElementById('ask-answer');
  var tools = document.getElementById('ask-tools'), list = document.getElementById('ask-tools-list');
  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var started = Date.now();
    btn.disabled = true; wait.hidden = false; err.hidden = true; out.hidden = true; tools.hidden = true;
    var timer = setInterval(function () { secs.textContent = Math.round((Date.now() - started) / 1000); }, 500);
    fetch('/api/ask', {method: 'POST', headers: {'Content-Type': 'application/json'},
                       body: JSON.stringify({question: q.value})})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data.error) { err.textContent = data.error; err.hidden = false; return; }
        out.textContent = data.text; out.hidden = false;       // textContent: never HTML
        list.textContent = '';
        (data.tool_calls || []).forEach(function (c) {
          var li = document.createElement('li');
          li.textContent = c.name + ' ' + JSON.stringify(c.arguments);
          list.appendChild(li);
        });
        tools.hidden = !(data.tool_calls || []).length;
      })
      .catch(function (e) { err.textContent = 'No se pudo consultar: ' + e; err.hidden = false; })
      .finally(function () { clearInterval(timer); btn.disabled = false; wait.hidden = true; });
  });
})();
