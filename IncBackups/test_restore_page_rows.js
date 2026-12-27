'use strict';
// The Restore V2 Backups page: what a repository says about its snapshots is shown as text and handed to the
// buttons as values. Run with: node IncBackups/test_restore_page_rows.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(__dirname + '/static/IncBackups/IncBackups.js', 'utf8');
const template = fs.readFileSync(__dirname + '/templates/IncBackups/RestoreV2Backup.html', 'utf8');
assert.match(template, /IncBackups\/IncBackups\.js.*restore-list-1/);
assert.match(template, /<tbody id="listsnapshots">/);

const controllerStart = source.indexOf("app.controller('restorev2backupoage'");
const controllerEnd = source.indexOf("app.controller('CreateV2Backup'", controllerStart);
const rowsStart = source.indexOf('function v2SnapshotRows(');
const rowsEnd = source.indexOf('function listpaths(', rowsStart);
assert.ok(controllerStart > 0 && controllerEnd > controllerStart && rowsStart > 0 && rowsEnd > rowsStart);

// A page of elements that only take text, attributes, children and listeners.
function page() {
    const made = [], byId = {};
    function element(name) {
        const node = {name, attributes: {}, children: [], listeners: {}, style: {}, textContent: '',
            setAttribute(key, value) { this.attributes[key] = String(value); },
            appendChild(child) { this.children.push(child); return child; },
            addEventListener(event, action) { (this.listeners[event] = this.listeners[event] || []).push(action); },
            click() { (this.listeners.click || []).forEach((action) => action()); }};
        for (const markup of ['innerHTML', 'outerHTML']) {
            Object.defineProperty(node, markup, {set() { throw new Error(markup + ' was set'); }});
        }
        node.insertAdjacentHTML = () => { throw new Error('insertAdjacentHTML was called'); };
        let id = '';
        Object.defineProperty(node, 'id', {get() { return id; }, set(value) { id = String(value); byId[id] = node; }});
        made.push(node);
        return node;
    }
    const list = element('tbody');
    list.id = 'listsnapshots';
    return {made, list, document: {createElement: element, getElementById(id) { return byId[id] || null; },
        write() { throw new Error('document.write was called'); }}};
}
function all(node, found = []) {
    found.push(node);
    node.children.forEach((child) => all(child, found));
    return found;
}

// 1. The rows of one snapshot.
const ID = 'a3f1c9d2'.repeat(8);
// Ordinary values, and values with the characters that mean something in a page: they must come out as they went in.
const PATHS = ['/home/example.com', 'exam_wp.sql', 'vmail-example.com.tar', '/home/example.com/a<b>&"c\'d{$ e $}'];
let p = page();
const context = {listpaths(...values) { context.toggled.push(values); }, toggled: []};
vm.runInNewContext(source.slice(rowsStart, rowsEnd), context);
const deleted = [], restored = [];
const rows = Array.from(context.v2SnapshotRows(p.document,
    {id: ID, time: '2026-12-27T05:01:02Z <i>', paths: PATHS, tags: ['x']},
    (...values) => deleted.push(values), (...values) => restored.push(values)));
assert.equal(rows.length, 3);
assert.deepEqual(rows.map((row) => row.name), ['tr', 'tr', 'tr']);
const nodes = rows.flatMap((row) => all(row));
const texts = nodes.filter((node) => node.children.length === 0).map((node) => node.textContent);
assert.deepEqual(texts, [ID, '2026-12-27T05:01:02Z <i>', 'Delete', '+',
    PATHS[0], 'Restore', PATHS[1], 'Restore', PATHS[2], 'Restore', PATHS[3], 'Restore']);
// Nothing from the repository is in an attribute; the only identifiers are made from the snapshot's own.
for (const node of nodes) {
    for (const value of Object.values(node.attributes)) {
        for (const text of PATHS.concat('2026-12-27T05:01:02Z <i>')) assert.ok(!value.includes(text), value);
    }
}
assert.deepEqual(nodes.map((node) => node.id).filter(Boolean), [ID + 'button', ID, 'inside']);
// The buttons hand the values on unchanged.
const buttons = nodes.filter((node) => node.name === 'button');
assert.equal(buttons.length, 2 + PATHS.length);
assert.ok(buttons.every((button) => button.attributes.type === 'button'));
buttons[0].click();
assert.deepEqual(deleted, [[ID]]);
buttons[1].click();
assert.deepEqual(context.toggled, [[ID, ID + 'button']]);
buttons.slice(2).forEach((button) => button.click());
assert.deepEqual(restored, PATHS.map((path) => [ID, path]));
// A snapshot without paths still gets its rows, and its Delete button.
assert.equal(context.v2SnapshotRows(page().document, {id: ID, time: ''}, () => {}, () => {}).length, 3);

// 2. The page's own handler puts those rows into the list, three for each snapshot.
p = page();
const scope = {selwebsite: 'example.com', testhabbi: 'local'};
let answered;
const notices = [];
const whole = source.slice(controllerStart, controllerEnd) + source.slice(rowsStart, rowsEnd);
const compile = () => { throw new Error('the list was compiled as markup'); };
vm.runInNewContext(whole, {
    app: {controller(name, factory) {
        if (name === 'restorev2backupoage') {
            factory(scope, {post(url, data, config) {
                assert.equal(url, '/IncrementalBackups/selectreporestorev2');
                assert.deepEqual(JSON.parse(JSON.stringify(data)), {Selectedrepo: 'local', Selectedwebsite: 'example.com'});
                assert.equal(config.headers['X-CSRFToken'], 'synthetic-csrf');
                return {then(ok) { answered = ok; }};
            }}, {}, compile);
        }
    }},
    document: p.document, getCookie() { return 'synthetic-csrf'; }, PNotify: function (options) { notices.push(options); },
    $: () => { throw new Error('the list was built through jQuery markup'); }, console: {log() {}},
});
scope.selectrepo();
answered({data: {status: 1, data: [[{}, [{id: ID, time: '2026-12-27T05:01:02Z', paths: PATHS},
    {id: '0b5e7a44'.repeat(8), time: '2026-12-26T05:01:02Z', paths: []}]]]}});
assert.equal(p.list.children.length, 6);
assert.equal(scope.backupLoading, true);
assert.deepEqual(all(p.list.children[0]).filter((node) => node.children.length === 0).map((node) => node.textContent),
    [ID, '2026-12-27T05:01:02Z', 'Delete']);
// A refusal is shown as a message and lists nothing.
p.list.children.length = 0;
scope.selectrepo();
answered({data: {status: 0, error_message: 'You are not authorized to access this resource.'}});
assert.equal(p.list.children.length, 0);
assert.equal(notices.length, 1);
assert.equal(notices[0].text, 'You are not authorized to access this resource.');
console.log('OK: snapshot rows are elements and text, buttons hand the values on unchanged, nothing is compiled as markup');
