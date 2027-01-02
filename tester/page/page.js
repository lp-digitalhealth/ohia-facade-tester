'use strict';
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var about, chart, chosen, current, referrals = [];      // a referral: {transport, made, sent, state}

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
    var h = document.querySelector('#step-' + step + ' h1');
    if (h) { h.tabIndex = -1; h.focus(); }                    // a screen reader says where we are now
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

  // 2. The chart, and the order
  function open() {
    return ask('/api/chart').then(function (got) { chart = got; draw(); show(2); });
  }
  function list(items) { var ul = el('ul'); items.forEach(function (i) { ul.append(el('li', i)); }); return ul; }
  function draw() {
    var p = chart.patient, side = clear($('person')), tabs = clear($('tabs'));
    $('practice').textContent = chart.practice.name;
    side.append(el('p', p.family_name + ', ' + p.given_name, 'name'), facts([['Born', p.birth_date], ['Sex', p.sex], ['Chart number', p.patient_number], ['Phone', p.phone]]),
      el('span', 'Allergies', 'label'), list(chart.allergies.map(function (a) { return a.name; })),
      el('span', 'Problems', 'label'), list(chart.problems.map(function (x) { return x.name; })),
      el('span', 'Insurance', 'label'), list(chart.coverage.map(function (c) { return c.plan || c.payer; })));
    Object.keys(PANES).forEach(function (name) {
      var t = el('button', name);
      t.addEventListener('click', function () { tab(name); });
      tabs.append(t);
    });
    tab('Summary');
    noOrder();
  }
  function button(id, words, work, main) {
    var b = el('button', words, main ? 'main' : '');
    b.id = id;
    b.addEventListener('click', function () { busy(b, function () { return Promise.resolve(work()); }); });
    return b;
  }
  function noOrder() {
    clear($('order')).append(el('p', 'No orders to sign.'), el('p', 'Transport: ' + chosen.title), button('add-order', 'Add order', search, true), button('other', 'Choose another transport', function () { show(1); }));
  }
  function field(name, input, value, locked) {
    var l = el('label', name);
    if (value) { input.value = value; }
    input.readOnly = Boolean(locked);
    l.append(input);
    return l;
  }
  function finder(name, id, words, results) {                 // a search box, and what it finds
    var box = el('div'), input = el('input'), found = el('div');
    input.id = id;
    input.placeholder = words;
    input.autocomplete = 'off';
    function look() {
      var typed = input.value.trim().toLowerCase();
      clear(found);
      var good = results.filter(function (r) { return (r.title + ' ' + r.about).toLowerCase().indexOf(typed) >= 0; });
      good.forEach(function (r) { var b = button(r.id, '', r.pick); b.className = 'pick'; b.append(el('strong', r.title), el('span', r.about)); found.append(b); });
      if (!good.length) { found.append(el('p', 'Nothing found.')); }
    }
    input.addEventListener('input', look);
    input.addEventListener('focus', look);                   // what can be chosen shows before anything is typed
    box.append(field(name, input), found);
    return box;
  }
  function search() {
    clear($('order')).append(finder('Search for an order', 'order-search', 'Type: referral', [
      { id: 'order-referral', title: 'Referral to a dental practice', about: 'Referral order, outside practice', pick: function () { details(false); } }]),
      button('cancel-order', 'Cancel', noOrder));
    $('order-search').focus();
  }
  function details(to) {
    var host = clear($('order')), o = chart.order, reason = el('textarea'), accept = button('accept', 'Accept', signing, true);
    reason.rows = 5;
    host.append(el('h3', 'Referral to a dental practice'));
    if (to) {
      host.append(field('Refer to (required)', el('input'), person(chart.dentist), true), field('Practice', el('input'), chart.dentist_practice.name, true));
    } else {
      host.append(finder('Refer to (required)', 'refer-to', 'Type a name, practice or specialty', [{ id: 'pick-dentist', title: person(chart.dentist),
        about: [chart.dentist.specialty, chart.dentist_practice.name, chart.dentist_practice.city].join(', '), pick: function () { details(true); } }]));
    }
    host.append(field('Reason for referral (required)', reason, o.reason, true), field('See by (required)', el('input'), o.seen_by, true),
      el('span', 'Diagnoses for this referral', 'label'), list(chart.problems.map(function (x) { return x.name + ' (' + x.icd10 + ')'; })),
      el('p', 'Reason, date and diagnoses are the published test case and can not be changed.', 'label'));
    if (!to) { accept.disabled = true; host.append(el('p', 'Missing required detail: Refer to', 'tell')); }
    host.append(accept, button('cancel-order', 'Cancel', noOrder));
    (to ? accept : $('refer-to')).focus();
    if (!to) { $('refer-to').classList.add('missing'); }
  }
  function signing() {
    clear($('order')).append(el('h3', 'Orders to sign: 1'), facts([['Referral to', person(chart.dentist) + ', ' + chart.dentist_practice.name], ['Reason', chart.order.reason],
      ['See by', chart.order.seen_by], ['Ordered by', person(chart.doctor)]]), button('sign', 'Sign order', sign, true), button('edit', 'Change details', function () { details(true); }));
    $('sign').focus();
  }
  function sign() {
    var transport = chosen;
    return ask('/api/prepare', { transport: transport.id }).then(function (made) {
      referrals.unshift({ transport: transport, made: made, sent: null, state: 'To send' });
      keep();
      noOrder();
      worklist(referrals[0]);
    });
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

  // 3. The list of outgoing referrals
  function worklist(referral) {
    current = referral || current;
    drawList();
    show(3);
  }
  function keep() {                                          // so that the list is still there after a reload
    $('open-list').hidden = !referrals.length;
    try {
      sessionStorage.setItem('referrals', JSON.stringify(referrals.map(function (r) { return { transport: r.transport, made: r.made, sent: r.sent, state: r.state === 'Sending' ? 'No answer yet' : r.state }; })));
    } catch (e) { /* no room, or not allowed: the list lasts until a reload */ }
  }
  function changed(r, state) {
    r.state = state;
    keep();
    if (!$('step-3').hidden) { drawList(); }
  }
  function drawList() {
    var t = clear($('list')), head = el('tr');
    ['Referral', 'Patient', 'Refer to', 'See by', 'Transport', 'Status', ''].forEach(function (h) { head.append(el('th', h)); });
    t.append(head);
    referrals.forEach(function (r) {
      var row = el('tr'), last = el('td'), o = el('button', 'Open');
      [r.made.number, chart.patient.family_name + ', ' + chart.patient.given_name, chart.dentist_practice.name, chart.order.seen_by, r.transport.title].forEach(function (c) { row.append(el('td', c)); });
      row.append(el('td', r.state, 'state'));
      o.setAttribute('aria-label', 'Open ' + r.made.number);
      o.addEventListener('click', function () { if (r.sent) { follow(r); } else { worklist(r); } });
      last.append(o);
      row.append(last);
      t.append(row);
    });
    detail();
  }
  function detail() {
    var host = clear($('detail')), r = current;
    host.hidden = !r || Boolean(r.sent);
    if (host.hidden) { return; }
    host.append(el('h2', 'Referral ' + r.made.number), el('p', r.transport.title + ', ' + Math.ceil(r.made.size / 1024) + ' KB, to the bridge at ' + about.bridge + (r.state === 'To send' ? '. Nothing is sent yet.' : '. It is being sent.')));
    if (r.transport.not_carried) { host.append(el('p', r.transport.not_carried, 'tell')); }
    r.made.parts.forEach(function (p) { var d = el('details'); d.append(el('summary', p.name), el('pre', p.text)); host.append(d); });
    var row = el('div', null, 'row');
    row.append(button('send-referral', 'Send referral', function () { return send(r); }, true), button('back', 'Back to the chart', function () { show(2); }));
    host.append(row);
    $('send-referral').disabled = r.state !== 'To send';
  }
  function send(r) {
    if (r.state !== 'To send') { return; }
    changed(r, 'Sending');
    return ask('/api/send', { number: r.made.number }).then(function (got) {
      r.sent = got;
      changed(r, got.accepted ? 'Sent' : got.accepted === null ? 'No answer yet' : 'Not taken');
      if (current === r && !$('step-3').hidden) { return follow(r); }      // else the person went on to something else
    }, function (e) { changed(r, 'To send'); throw e; });
  }

  // 4. Where it is now
  function follow(r) {
    current = r;
    clear($('stored'));
    notes(r);
    way(r, null);
    $('look').hidden = r.sent.accepted === false;
    $('look').disabled = false;
    show(4);
    return r.sent.accepted === false ? undefined : look(r);
  }
  function way(r, found, trouble) {
    var host = clear($('way')), sent = r.sent;
    function stop(title, words, state) { var li = el('li', null, state); li.append(el('strong', title), el('span', words)); host.append(li); }
    stop(chart.practice.name, (sent.accepted === false ? 'Tried to send ' : 'Sent ') + sent.number + ' as ' + r.transport.title + '.', sent.accepted === false ? 'unsure' : 'good');
    stop('Bridge', sent.accepted ? 'Took the referral.' + (sent.file ? ' It wrote a file: ' + sent.file : '') : sent.why, sent.accepted ? 'good' : sent.accepted === null ? 'unsure' : 'bad');
    if (sent.accepted === false) { return; }
    var last = about.server ? 'FHIR server' : 'Stored records';
    if (trouble) { stop(last, trouble, 'bad'); return; }
    if (!found) { stop(last, 'Looking.', ''); return; }
    if (found.found) {
      stop(last, 'The referral is on ' + found.where + '.', 'good');
      if (!found.answers) { return; }                        // this bridge keeps no answers for the practice
      if (!found.answers.length) { stop(chart.dentist_practice.name, 'No answer yet.', ''); }
      found.answers.forEach(function (a) { stop(chart.dentist_practice.name, a.title + (a.at ? ', ' + new Date(a.at).toLocaleString() : '') + '.', a.good ? 'good' : 'bad'); });
      return;
    }
    stop(last, 'The referral is not on ' + found.where + '.' + (sent.file ? ' The bridge writes files and is not connected to the FHIR server.' : found.hint ? ' ' + found.hint : ' If the bridge\'s setting ODE_ADAPTER_DRY_RUN is true, or it is not connected to this server, it stores nothing here.'), 'bad');
  }
  function look(r) {
    return ask('/api/follow?number=' + encodeURIComponent(r.made.number)).then(function (got) {
      var f = got.found;
      if (f) { changed(r, f.progress || f.task_status || r.state); }
      if (current !== r) { return; }                          // another referral was opened meanwhile
      way(r, got);
      var host = clear($('stored'));
      if (!f) { return; }
      var box = el('div', null, 'box');
      box.id = 'stored-referral';
      box.append(el('h2', 'As stored on ' + got.where), facts([['Patient', [f.patient, f.birth_date && 'born ' + f.birth_date].filter(Boolean).join(', ')], ['Reason', f.reason],
        ['See by', f.seen_by || 'Not given'], ['Problems linked to the referral', String(f.problems)], ['Insurance linked to the referral', String(f.insurance)],
        ['Referral', [f.request_status, f.request_at].filter(Boolean).join(', ')], ['Task', [f.task_status, f.progress, f.task_at].filter(Boolean).join(', ')], ['Patient record', f.patient_at]]));
      host.append(box);
      (got.answers || []).filter(function (a) { return a.message; }).forEach(function (a) {
        var d = el('details', null, 'answer');
        d.append(el('summary', 'The dentist\'s answer as it came back, HL7 v2 in a 360X package: ' + a.title), el('pre', a.message));
        host.append(d);
      });
    }).catch(function (e) { if (current === r) { clear($('stored')); way(r, null, e.message); } });
  }
  function notes(r) {
    var host = clear($('notes'));
    if (!r.sent.notes.length) { return; }
    var box = el('div', null, 'box');
    box.append(el('h2', 'What the bridge tells the dentist'), list(r.sent.notes));
    host.append(box);
  }

  $('look').addEventListener('click', function () { var r = current; busy($('look'), function () { return look(r); }); });
  $('to-list').addEventListener('click', function () { worklist(); });
  $('open-list').addEventListener('click', function () { worklist(); });
  $('again').addEventListener('click', function () { show(1); });
  ask('/api/about').then(function (got) {
    about = got;
    $('where').textContent = 'Bridge: ' + got.bridge + (got.server ? ' | FHIR server: ' + got.server : '');
    transports();
    var kept = [];
    try { kept = JSON.parse(sessionStorage.getItem('referrals')) || []; } catch (e) { /* nothing was kept */ }
    if (!kept.length) { return; }
    return ask('/api/chart').then(function (c) { chart = c; referrals = kept.concat(); keep(); });
  }).catch(problem);
}());
