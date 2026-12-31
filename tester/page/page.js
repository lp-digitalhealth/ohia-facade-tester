'use strict';
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var about, chart, chosen, ready, sent;

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined && text !== null) { e.textContent = text; }
    if (cls) { e.className = cls; }
    return e;
  }
  function clear(e) { e.replaceChildren(); return e; }
  function ask(path, body) {
    var how = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
    return fetch(path, how).catch(function () { throw new Error('The tester does not answer. Is it still running?'); }).then(function (r) {
      return r.json().then(function (got) { if (!r.ok) { throw new Error(got.error); } return got; });
    });
  }
  function problem(e) { $('problem').textContent = e ? e.message : ''; $('problem').hidden = !e; }
  function show(step) {
    problem();
    [1, 2, 3, 4].forEach(function (n) { $('step-' + n).hidden = n !== step; });
    document.querySelectorAll('#steps li').forEach(function (li) {
      if (Number(li.dataset.step) === step) { li.setAttribute('aria-current', 'step'); } else { li.removeAttribute('aria-current'); }
    });
    window.scrollTo(0, 0);
  }
  function busy(button, work) {
    button.disabled = true;
    return work().catch(problem).finally(function () { button.disabled = false; });
  }
  function facts(rows) {
    var dl = el('dl');
    rows.forEach(function (r) { if (r[1] !== null && r[1] !== undefined && r[1] !== '') { dl.append(el('dt', r[0]), el('dd', r[1])); } });
    return dl;
  }
  function table(heads, rows) {
    var t = el('table'), tr = el('tr');
    heads.forEach(function (h) { tr.append(el('th', h)); });
    t.append(tr);
    rows.forEach(function (r) { var row = el('tr'); r.forEach(function (c) { row.append(el('td', c || '')); }); t.append(row); });
    return t;
  }
  var person = function (p) { return [p.prefix, p.given_name, p.family_name].filter(Boolean).join(' ') + (p.suffix ? ', ' + p.suffix : ''); };

  // 1. The transport
  function transports() {
    var host = clear($('transports'));
    about.transports.forEach(function (t) {
      var b = el('button');
      b.id = 'transport-' + t.id;
      b.append(el('strong', t.title), el('span', t.what));
      if (!t.ready) { b.disabled = true; b.append(el('em', 'Not ready: the bridge does not take this yet.')); }
      b.addEventListener('click', function () { chosen = t; busy(b, open); });
      host.append(b);
    });
  }

  // 2. The chart
  function open() {
    return ask('/api/chart').then(function (got) { chart = got; draw(); show(2); });
  }
  function draw() {
    var p = chart.patient, b = clear($('banner')), order = chart.order;
    $('practice').textContent = chart.practice.name;
    b.append(el('span', p.family_name + ', ' + p.given_name, 'name'));
    [['Born', p.birth_date], ['Sex', p.sex], ['Chart', p.patient_number], ['Phone', p.phone], ['Allergies', chart.allergies.map(function (a) { return a.name; }).join('; ')]]
      .forEach(function (f) { var s = el('span'); s.append(el('span', f[0], 'label'), document.createTextNode(f[1])); b.append(s); });
    var tabs = clear($('tabs'));
    Object.keys(PANES).forEach(function (name) {
      var t = el('button', name);
      t.addEventListener('click', function () { tab(name); });
      tabs.append(t);
    });
    tab('Summary');
    var side = clear($('order'));
    side.append(el('h2', 'Referral order'), facts([['Refer to', person(chart.dentist)], ['Practice', chart.dentist_practice.name], ['Reason', order.reason],
      ['See by', order.seen_by], ['Ordered by', person(chart.doctor)], ['Transport', chosen.title]]));
    if (chosen.not_carried) { side.append(el('p', chosen.not_carried, 'tell')); }
    var go = el('button', 'Send referral', 'main'), other = el('button', 'Choose another transport');
    go.id = 'send-referral';
    go.addEventListener('click', function () { busy(go, prepare); });
    other.addEventListener('click', function () { show(1); });
    side.append(go, other);
  }
  function block(title, body) { var d = el('div'); d.append(el('h2', title), body); return d; }
  var problems = function () { return table(['Problem', 'ICD-10', 'Since', 'Status'], chart.problems.map(function (x) { return [x.name, x.icd10, x.onset, x.status]; })); };
  var medications = function () { return table(['Medication', 'Note', 'Status'], chart.medications.map(function (x) { return [x.name, x.note, x.status]; })); };
  var allergies = function () { return table(['Allergy', 'Reaction', 'Status'], chart.allergies.map(function (x) { return [x.name, x.reaction, x.none_known ? '' : x.status]; })); };
  var note = function () {
    var d = el('div');
    d.append(el('p', person(chart.doctor) + ', ' + chart.note.written_at.slice(0, 10), 'label'), el('h2', 'History'), el('p', chart.note.history, 'note'),
      el('h2', 'Assessment and plan'), el('p', chart.note.assessment, 'note'));
    return d;
  };
  var PANES = {
    Summary: function () { var d = el('div', null, 'two'); d.append(block('Problems', problems()), block('Medications', medications()), block('Allergies', allergies()), block('Last visit', note())); return d; },
    Problems: problems, Medications: medications, Allergies: allergies,
    Insurance: function () {
      return table(['Kind', 'Payer', 'Plan', 'Member ID', 'Valid'], chart.coverage.map(function (c) { return [c.kind, c.payer, c.plan, c.member_id, c.valid_from + ' to ' + c.valid_to]; }));
    },
    'Visit note': note,
  };
  function tab(name) {
    document.querySelectorAll('#tabs button').forEach(function (t) { if (t.textContent === name) { t.setAttribute('aria-current', 'true'); } else { t.removeAttribute('aria-current'); } });
    var pane = clear($('pane'));
    if (name !== 'Summary') { pane.append(el('h2', name)); }
    pane.append(PANES[name]());
  }

  // 3. What is sent
  function prepare() {
    return ask('/api/prepare', { transport: chosen.id }).then(function (got) {
      ready = got;
      $('sent-about').textContent = chosen.title + ', referral ' + got.number + ', ' + Math.ceil(got.size / 1024) + ' KB, to the bridge at ' + about.bridge + '. Nothing is sent yet.';
      var host = clear($('parts'));
      got.parts.forEach(function (p, n) { var d = el('details'); d.open = n === 0; d.append(el('summary', p.name), el('pre', p.text)); host.append(d); });
      show(3);
    });
  }
  function send() {
    return ask('/api/send', { number: ready.number }).then(function (got) {
      sent = got;
      show(4);
      clear($('stored'));
      notes();
      way(null);
      $('look').hidden = !got.accepted;
      if (got.accepted) { return look(); }
    });
  }

  // 4. Where it is now
  function way(found, trouble) {
    var host = clear($('way'));
    function stop(title, words, state) { var li = el('li', null, state); li.append(el('strong', title), el('span', words)); host.append(li); }
    stop(chart.practice.name, 'Sent ' + sent.number + ' as ' + chosen.title + '.', 'good');
    stop('Bridge', sent.accepted ? 'Took the referral.' + (sent.file ? ' It wrote a file: ' + sent.file : '') : sent.why, sent.accepted ? 'good' : 'bad');
    if (!sent.accepted) { return; }
    var last = about.server ? 'FHIR server' : 'Stored records';
    if (trouble) { stop(last, trouble, 'bad'); return; }
    if (!found) { stop(last, 'Looking.', ''); return; }
    if (found.found) { stop(last, 'The referral is on ' + found.where + '.', 'good'); return; }
    stop(last, 'The referral is not on ' + found.where + '.' + (sent.file ? ' The bridge writes files and is not connected to the FHIR server.' : ''), 'bad');
  }
  function look() {
    return ask('/api/follow?number=' + encodeURIComponent(sent.number)).then(function (got) {
      way(got);
      var host = clear($('stored')), f = got.found;
      if (!f) { return; }
      var box = el('div', null, 'box');
      box.id = 'stored-referral';
      box.append(el('h2', 'As stored on ' + got.where), facts([['Patient', [f.patient, f.birth_date && 'born ' + f.birth_date].filter(Boolean).join(', ')], ['Reason', f.reason],
        ['See by', f.seen_by || 'Not given'], ['Problems linked to the referral', String(f.problems)], ['Insurance linked to the referral', String(f.insurance)],
        ['Referral', [f.request_status, f.request_at].filter(Boolean).join(', ')], ['Task', [f.task_status, f.progress, f.task_at].filter(Boolean).join(', ')], ['Patient record', f.patient_at]]));
      host.append(box);
    }).catch(function (e) { way(null, e.message); });
  }
  function notes() {
    var host = clear($('notes'));
    if (!sent.notes.length) { return; }
    var box = el('div', null, 'box'), ul = el('ul');
    sent.notes.forEach(function (n) { ul.append(el('li', n)); });
    box.append(el('h2', 'What the bridge tells the dentist'), ul);
    host.append(box);
  }

  $('send').addEventListener('click', function () { busy($('send'), send); });
  $('back').addEventListener('click', function () { show(2); });
  $('look').addEventListener('click', function () { busy($('look'), look); });
  $('again').addEventListener('click', function () { show(1); });
  ask('/api/about').then(function (got) {
    about = got;
    $('where').textContent = 'Bridge: ' + got.bridge + (got.server ? ' | FHIR server: ' + got.server : '');
    transports();
  }).catch(problem);
}());
