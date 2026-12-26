/** The CHILD half of what a pinned widget keeps: the script its frame carries when its host stores
 *  its changes (a tile on Home). A sealed frame has no storage of its own, and every script that
 *  asks for `localStorage` there gets an error.
 *
 *  Two kinds of change are kept, as text under a name, and told to the parent as
 *  `widget-keep {changes}`:
 *   · **`localStorage`** (`store:` names), filled before the widget's own scripts run.
 *   · **its fields** (`field:` names): a box, a group of choices, a text field, a list to pick from
 *     or an editable region, found by its id, name, label or the text beside it. After each click
 *     or key the fields that changed are kept, whoever changed them, so a "Clear" button counts.
 *
 *  Once loaded it says what it can't keep, as `widget-keep-report`, for the line under the widget.
 *
 *  Rules this script must not lose:
 *   · **Some fields are never kept**: one for a password, a one-time code or a card, by its type or
 *     its `autocomplete`, named or not. One look is enough: a field once seen as such is out for
 *     good, also when a "show" button makes it text, and what was kept under its name goes.
 *   · **Fields are filled after the widget's own load handlers**, which may still fill a list. A
 *     value a field doesn't take is not forced on it, and not saved over until the person changes
 *     that field.
 *   · **Only a field that was there by then.** One a script builds later can carry the same id for
 *     another item. A field that is drawn again is followed when just one matches it.
 *
 *  Exported as SOURCE so those rules are executed by keptValues.test.ts, not grepped for. */
export const KEPT_SCRIPT_SOURCE = `function(given, most){
  var kept = Object.create(null), fields = [], ready = false;
  var said = {type: 'widget-keep-report', stores: false, nameless: false, unkept: false};
  Object.keys(given).forEach(function(n){ kept[n] = given[n]; });
  function say(){ if (ready) parent.postMessage(said, '*'); }

  // *v* null: the name is gone.
  function put(n, v){
    if (v === null ? !(n in kept) : kept[n] === v) return;
    var changes = Object.create(null);
    changes[n] = v;
    if (v === null) delete kept[n]; else { kept[n] = v; makeRoom(changes); }
    parent.postMessage({type: 'widget-keep', changes: changes}, '*');
  }
  // A widget rewritten each day leaves names of fields it no longer has. They go when the tile is
  // full, and no sooner: the next version may have the field again.
  function makeRoom(changes){
    if (!ready || (Object.keys(kept).length <= most.names
      && new TextEncoder().encode(JSON.stringify(kept)).length <= most.bytes)) return;
    Object.keys(kept).forEach(function(n){
      if (n.indexOf('field:') || fields.some(function(f){ return f.name === n; })) return;
      delete kept[n];
      changes[n] = null;
    });
  }

  function stored(n){ if (!said.stores) { said.stores = true; say(); } return 'store:' + n; }
  function names(){
    return Object.keys(kept).filter(function(n){ return !n.indexOf('store:'); }).map(function(n){ return n.slice(6); });
  }
  var storage = {
    getItem: function(n){ n = stored(n); return n in kept ? kept[n] : null; },
    setItem: function(n, v){ put(stored(n), String(v)); },
    removeItem: function(n){ put(stored(n), null); },
    clear: function(){ names().forEach(function(n){ put('store:' + n, null); }); },
    key: function(i){ var n = names()[i]; return n === undefined ? null : n; }
  };
  // A Proxy, because \`localStorage.city = 'Oslo'\` and \`delete localStorage.city\` are storage too.
  Object.defineProperty(window, 'localStorage', {configurable: true, value: new Proxy(storage, {
    get: function(t, n){
      return n === 'length' ? names().length : n in t ? t[n] : typeof n === 'string' ? kept[stored(n)] : undefined;
    },
    set: function(t, n, v){ put(stored(n), String(v)); return true; },
    deleteProperty: function(t, n){ put(stored(n), null); return true; },
    has: function(t, n){ return n in t || (typeof n === 'string' && 'store:' + n in kept); },
    ownKeys: names,
    getOwnPropertyDescriptor: function(t, n){
      return typeof n === 'string' && 'store:' + n in kept
        ? {value: kept['store:' + n], writable: true, enumerable: true, configurable: true} : undefined;
    }
  })});

  var NOT_A_VALUE = /^(button|submit|reset|image|hidden)$/;
  var NEVER_KEPT = /^(one-time-code|current-password|new-password|cc-.+)$/;
  var never = new WeakSet();
  function isNever(type, hint){
    return String(type || '').toLowerCase() === 'password'
      || String(hint || '').toLowerCase().split(/\\s+/).some(function(t){ return NEVER_KEPT.test(t); });
  }
  function neverKept(el){
    if (isNever(el.type, el.getAttribute('autocomplete'))) never.add(el);
    return never.has(el);
  }
  function drop(f){ put(f.name, null); fields = fields.filter(function(g){ return g !== f; }); }
  // Each change of a field's kind is looked at, what it was before included: a script can make a
  // field a password's and text again between two clicks.
  new MutationObserver(function(records){
    records.forEach(function(r){
      var type = r.attributeName === 'type';
      if (isNever(type ? r.oldValue : '', type ? '' : r.oldValue)) never.add(r.target);
      if (neverKept(r.target)) fields.forEach(function(f){ if (f.els[0] === r.target) drop(f); });
    });
  }).observe(document, {subtree: true, attributes: true, attributeOldValue: true, attributeFilter: ['type', 'autocomplete']});

  function isField(el){ return /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName); }
  function words(node){
    return !node || /^(SCRIPT|STYLE)$/.test(node.nodeName) ? '' : node.textContent.trim().replace(/\\s+/g, ' ').slice(0, 80);
  }
  function isGroup(el){ return el.type === 'radio' && !!el.name; }
  function nameOf(el){
    if (isGroup(el)) return el.name;
    if (el.id) return el.id;
    if (el.name) return el.type === 'checkbox' && el.hasAttribute('value') ? el.name + '=' + el.value : el.name;
    var name = el.getAttribute('aria-label') || words(el.labels && el.labels[0]) || el.getAttribute('placeholder')
      || words(el.nextSibling) || words(el.previousSibling) || words(el.previousElementSibling) || words(el.nextElementSibling);
    for (var p = el.parentNode; !name && p && p !== document.body; p = p.parentNode) name = words(p);
    return name || '';
  }
  // Which of its group a choice is.
  function choice(el){ return el.hasAttribute('value') ? el.value : el.id || words(el.labels && el.labels[0]) || 'on'; }
  function chosen(f){ return isGroup(f.els[0]) ? f.els.filter(function(el){ return el.checked; })[0] : f.els[0]; }
  function read(f){
    var el = f.els[0];
    if (isGroup(el)) return chosen(f) ? choice(chosen(f)) : '';
    if (el.type === 'checkbox' || el.type === 'radio') return el.checked ? 'on' : 'off';
    if (el.type === 'select-multiple') {
      return JSON.stringify([].slice.call(el.selectedOptions).map(function(o){ return o.value; }));
    }
    return isField(el) ? el.value : el.innerHTML;
  }
  function write(f, v){
    var el = f.els[0];
    if (isGroup(el)) f.els.forEach(function(one){ one.checked = v !== '' && choice(one) === v; });
    else if (el.type === 'checkbox' || el.type === 'radio') el.checked = v === 'on';
    else if (el.type === 'select-multiple') {
      var picked = [];
      try { picked = JSON.parse(v); } catch (x) {}
      [].forEach.call(el.options, function(o){ o.selected = picked.indexOf(o.value) >= 0; });
    }
    else if (isField(el)) el.value = v;
    else el.innerHTML = v;
  }
  function all(){
    return [].filter.call(document.querySelectorAll('input,select,textarea,[contenteditable]'), function(el){
      return el.getAttribute('contenteditable') !== 'false' && !NOT_A_VALUE.test(el.type);
    });
  }
  // The widget drew the field again: go on with the one that matches it, if just one does.
  function follow(f){
    if (f.els.every(function(el){ return el.isConnected; })) return;
    var now = all().filter(function(el){
      return el.type === f.type && nameOf(el) === f.base && !neverKept(el)
        && !fields.some(function(g){ return g !== f && g.els.indexOf(el) >= 0; });
    });
    if (now.length === 1 || (now.length && isGroup(now[0]))) { f.els = now; return; }
    drop(f);
    if (now.length) { said.nameless = true; say(); }
  }
  function keepChanged(changed){
    fields.slice().forEach(function(f){
      if (neverKept(f.els[0])) drop(f); else follow(f);
      if (fields.indexOf(f) < 0) return;
      var now = read(f);
      if (f.held ? f.els.indexOf(changed) < 0 : now === f.last) return;
      f.held = false;
      f.last = now;
      put(f.name, now);
    });
  }

  function start(){
    var seen = Object.create(null), groups = Object.create(null);
    all().forEach(function(el){
      var base = nameOf(el), group = isGroup(el);
      if (group && groups[base]) { groups[base].els.push(el); return; }
      seen[base] = (seen[base] || 0) + 1;
      var f = {els: [el], type: el.type, base: base, held: false, last: '',
        name: 'field:' + base + (seen[base] > 1 ? ' ' + seen[base] : '')};
      if (neverKept(el) || el.type === 'file') { said.unkept = true; if (base) put(f.name, null); return; }
      if (!base) { said.nameless = true; return; }
      if (group) groups[base] = f;
      fields.push(f);
    });
    fields.forEach(function(f){
      f.last = read(f);
      var v = kept[f.name];
      if (v === undefined || v === f.last) return;
      write(f, v);
      if (isField(f.els[0]) && read(f) !== v) { write(f, f.last); f.held = true; return; }
      f.last = read(f);
      // The widget's own script draws from its fields as they change (a total, a progress bar).
      ['input', 'change'].forEach(function(type){ (chosen(f) || f.els[0]).dispatchEvent(new Event(type, {bubbles: true})); });
    });
    ready = true;
    say();
    // A moment later, once the widget's own handler has run too.
    ['input', 'change', 'click', 'keyup'].forEach(function(type){
      document.addEventListener(type, function(e){
        var changed = type === 'input' || type === 'change' ? e.target : null;
        setTimeout(function(){ keepChanged(changed); }, 0);
      }, true);
    });
  }
  window.addEventListener('load', function(){ setTimeout(start, 0); });
}`

/** How much one tile keeps: how many names, and the UTF-8 bytes of them all as JSON. The gateway's
 *  own limits (`views_store.KEPT_MAX_NAMES`, `KEPT_MAX_BYTES`), so the page need not ask it. */
export const KEPT_MOST = { names: 64, bytes: 32 * 1024 }

/** The names that changed in what a widget keeps: their text, or null for one that is gone. */
export type KeptChanges = Record<string, string | null>

/** What a loaded frame says of itself: whether its script used the storage, whether it holds a
 *  field nothing names, and whether it holds one that is never kept. */
export interface KeepReport { stores: boolean; nameless: boolean; unkept: boolean }

/** *values* with *changes* joined in, name by name. */
export function joinKept(values: Record<string, string>, changes: KeptChanges): Record<string, string> {
  return Object.fromEntries(
    Object.entries({ ...values, ...changes }).filter((entry): entry is [string, string] => entry[1] !== null),
  )
}

/** Whether a tile can keep these. */
export function fitsInTile(values: Record<string, string>): boolean {
  return Object.keys(values).length <= KEPT_MOST.names
    && new TextEncoder().encode(JSON.stringify(values)).length <= KEPT_MOST.bytes
}

/** The script element that gives a widget's frame what it keeps. The values are text inside a
 *  string: none of them can end the element, or be read as code. */
export function keptScript(values: Record<string, string>): string {
  const given = JSON.stringify(JSON.stringify(values)).replace(/</g, '\\u003c')
  return `<script>\n(${KEPT_SCRIPT_SOURCE})(JSON.parse(${given}), ${JSON.stringify(KEPT_MOST)});\n</script>`
}
