/* A message is shown in a frame without scripts, from markup the panel wrote itself. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname, name), 'utf8');
const source = read('static/webmail/webmail.js');
const HTML = 'http://www.w3.org/1999/xhtml';

function tree(nodes) {
    nodes.forEach((node, index) => { node.nextSibling = nodes[index + 1] || null; });
    return {firstChild: nodes[0] || null};
}
const text = value => ({nodeType: 3, nodeValue: value});
const other = (nodeType, value) => ({nodeType, nodeValue: value});
function element(localName, attributes = {}, children = [], namespaceURI = HTML) {
    return Object.assign(tree(children), {
        nodeType: 1, localName, namespaceURI,
        hasAttribute: name => Object.hasOwn(attributes, name),
        getAttribute: name => attributes[name]
    });
}

function harness(parsed) {
    let controller;
    const directives = {}, editor = {innerHTML: ''}, frames = [], listeners = {}, requests = [];
    const scope = {$on() {}, $evalAsync(callback) { callback(); }};
    const window = {
        location: {origin: 'https://panel.example.com:8090'},
        getComputedStyle: () => ({
            color: 'rgb(20, 20, 20)', fontFamily: '"Inter", sans-serif', fontSize: '14px', lineHeight: '22.4px',
            getPropertyValue: name => name === '--border-color' ? ' #dde3ea' : ''
        }),
        addEventListener(name, callback) { listeners[name] = callback; },
        removeEventListener(name) { delete listeners[name]; }
    };
    const sandbox = {
        app: {filter() {}, directive(name, factory) { directives[name] = factory; },
            controller(name, parts) { controller = parts.at(-1); }},
        getCookie: () => 'token', PNotify: function() {}, console, window,
        document: {
            getElementById: () => editor,
            createElement(name) {
                const frame = {name, attributes: {}, style: {}, events: {},
                    setAttribute(key, value) { this.attributes[key] = value; },
                    addEventListener(key, callback) { this.events[key] = callback; }};
                frames.push(frame);
                return frame;
            }
        },
        DOMParser: class { parseFromString(html, type) {
            assert.equal(type, 'text/html');
            sandbox.lastParsed = html;
            return {body: tree(parsed || [])};
        } },
        setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
        angular: {identity: value => value}
    };
    vm.runInNewContext(source, sandbox, {filename: 'webmail.js'});
    const http = {post(url, payload) {
        const request = {url, payload}; requests.push(request);
        return {then(success) { request.respond = data => success({data}); }};
    }};
    controller(scope, http, {trustAsHtml: () => { throw Error('Message markup was handed to the page.'); }},
        callback => callback());
    scope.currentEmail = 'user@example.com';
    const markup = vm.runInNewContext('wmMessageMarkup', sandbox);
    return {scope, directives, editor, frames, listeners, requests, sandbox, markup};
}

function show(h, message) {
    let watched;
    const host = {children: [], clientWidth: 600, appendChild(frame) { frame.parentNode = this; this.children.push(frame); },
        removeChild(frame) { this.children = this.children.filter(child => child !== frame); }};
    const scope = {$watch(name, callback) { assert.equal(name, 'openMsg'); watched = callback; },
        $on(name, callback) { assert.equal(name, '$destroy'); host.destroy = callback; }};
    h.directives.wmMessageFrame().link(scope, [host], {wmMessageFrame: 'openMsg'});
    watched(message);
    host.show = watched;
    return host;
}

test('the browser keeps the same elements and attributes as the server', () => {
    const python = read('services/email_parser.py');
    const list = name => python.split(name + ' = {')[1].split('}')[0].match(/'[^']+'/g).map(word => word.slice(1, -1)).sort();
    const {markup} = harness();
    assert.deepEqual([...markup.elements].sort(), list('SAFE_TAGS'));
    assert.deepEqual([...markup.attributes].sort(), list('SAFE_ATTRS'));
});

test('ordinary message markup is kept', () => {
    const {markup} = harness();
    assert.equal(markup.content(tree([
        element('p', {align: 'center'}, [text('Prices & terms, 1 < 2'), element('br'),
            element('b', {}, [text('Thank you')])]),
        element('table', {border: '1', cellpadding: '4'}, [element('tr', {}, [element('td', {colspan: '2'}, [text('Total')])])]),
        element('img', {src: '/webmail/api/proxyImage?url=aHR0cHM6Ly9leGFtcGxlLm5ldC9hLnBuZw==', alt: 'Logo "A"', width: '40'}),
        element('img', {src: 'cid:logo@example.net'})
    ])), '<p align="center">Prices &amp; terms, 1 &lt; 2<br><b>Thank you</b></p>' +
        '<table cellpadding="4" border="1"><tr><td colspan="2">Total</td></tr></table>' +
        '<img src="/webmail/api/proxyImage?url=aHR0cHM6Ly9leGFtcGxlLm5ldC9hLnBuZw==" alt="Logo &quot;A&quot;" width="40">' +
        '<img src="cid:logo@example.net">');
});

test('only listed elements, attributes and plain text are written', () => {
    const {markup} = harness();
    assert.equal(markup.content(tree([
        text('one '), other(8, 'dropped'), other(4, 'dropped'), other(7, 'dropped'),
        element('object', {}, [text('dropped')]),
        element('p', {}, [text('dropped')], 'urn:another-namespace'),
        element('P', {id: 'dropped', style: 'dropped', title: 'kept'}, [text('two')])
    ])), 'one <p title="kept">two</p>');
});

test('links open outside the panel and name a whole address', () => {
    const {markup} = harness();
    const link = href => markup.content(tree([element('a', {href, target: '_self', rel: 'x'}, [text('Open')])]));
    const outside = ' target="_blank" rel="noopener noreferrer">Open</a>';
    assert.equal(link('https://example.net/a?b=1&c=2'), '<a href="https://example.net/a?b=1&amp;c=2"' + outside);
    assert.equal(link('mailto:help@example.net'), '<a href="mailto:help@example.net"' + outside);
    for (const address of ['', '#part', '/base/', 'notes.html', 'https:/base/', 'other:address']) {
        assert.equal(link(address), '<a>Open</a>', address);
    }
});

test('pictures come from the picture proxy or from the message', () => {
    const {markup} = harness();
    for (const src of ['', '/base/logo.png', 'https://example.net/a.png', '/webmail/api/proxyImage?url=a&b=c']) {
        assert.equal(markup.content(tree([element('img', {src})])), '<img>', src);
    }
});

test('the frame of a message allows no script', () => {
    const h = harness([element('p', {}, [text('Hello')])]);
    const host = show(h, {body_html: '<p>Hello</p>', body_text: 'not used'});
    assert.equal(host.children.length, 1);
    const frame = host.children[0];
    assert.equal(frame.name, 'iframe');
    const allowed = frame.attributes.sandbox.split(' ');
    assert.ok(allowed.length > 0);
    assert.ok(!allowed.includes('allow-scripts'));
    assert.ok(!allowed.some(word => word.startsWith('allow-top-navigation')));
    assert.ok(!allowed.includes('allow-forms'));
    assert.match(frame.srcdoc, /default-src 'none'; img-src 'self' https:\/\/panel\.example\.com:8090;/);
    assert.doesNotMatch(frame.srcdoc, /script-src/);
    assert.match(frame.srcdoc, /<body><p>Hello<\/p><\/body>/);
    assert.equal(h.sandbox.lastParsed, '<p>Hello</p>');
    assert.match(frame.srcdoc, /3px solid #dde3ea/);
});

test('a text message is shown as text', () => {
    const h = harness();
    const host = show(h, {body_html: '', body_text: 'Price < 20 & "new"\nBye'});
    assert.match(host.children[0].srcdoc, /<body><pre>Price &lt; 20 &amp; &quot;new&quot;\nBye<\/pre><\/body>/);
});

test('the frame follows its message and leaves nothing behind', () => {
    const h = harness();
    const host = show(h, {body_text: 'First'});
    const page = {body: {getBoundingClientRect: () => ({height: 812.3})}, documentElement: {scrollWidth: 600, clientWidth: 600}};
    host.children[0].contentDocument = page;
    host.children[0].events.load();
    assert.equal(host.children[0].style.height, '813px');
    page.documentElement.scrollWidth = 900;
    h.listeners.resize();
    assert.equal(host.children[0].style.height, '831px');
    host.show({body_text: 'Second'});
    assert.equal(host.children.length, 1);
    assert.match(host.children[0].srcdoc, /Second/);
    host.show(null);
    assert.equal(host.children.length, 0);
    host.destroy();
    assert.deepEqual(h.listeners, {});
});

test('opening a message hands no trusted markup to the page', () => {
    const h = harness();
    h.scope.loadMessages();
    h.requests.at(-1).respond({status: 1, messages: [{uid: 1}], total: 1, pages: 1});
    h.scope.openMessage(h.scope.messages[0]);
    h.requests.at(-1).respond({status: 1, message: {uid: 1, body_html: '<p>Hello</p>'}});
    assert.equal(h.scope.viewMode, 'read');
    assert.equal(h.scope.openMsg.body_html, '<p>Hello</p>');
    const template = read('templates/webmail/index.html');
    assert.match(template, /wm-message-frame="openMsg"/);
    assert.doesNotMatch(template, /ng-bind-html/);
});

for (const action of ['replyTo', 'replyAll', 'forwardMsg']) {
    test(action + ' quotes the markup the panel wrote', () => {
        const h = harness([element('p', {title: 'kept', id: 'dropped'}, [text('Original message')]), other(8, 'dropped')]);
        h.scope.openMsg = {from: 'sender@example.com', to: 'user@example.com', subject: 'Hi', date: 'today',
            body_html: '<p>Original message</p>'};
        h.scope[action]();
        assert.match(h.editor.innerHTML, /<p title="kept">Original message<\/p>/);
        assert.doesNotMatch(h.editor.innerHTML, /dropped/);
    });
}
