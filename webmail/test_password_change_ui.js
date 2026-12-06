/* The Change password form: what the page sends, and what it keeps; and where
 * the page goes when its mailbox sign-in has ended.
 * Run with: node --test webmail/test_password_change_ui.js
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, 'static/webmail/webmail.js'), 'utf8');
const URL = '/webmail/api/changePassword';

// What a browser keeps for one tab, also across a reload of the page.
function tabStorage() {
    const kept = {};
    return {getItem: name => name in kept ? kept[name] : null,
            setItem(name, value) { kept[name] = String(value); }};
}

function page(sessionStorage, clock) {
    let controller;
    const requests = [];
    const directives = {};
    const notes = [];
    const forms = [];
    const scope = {$on() {}, $evalAsync(callback) { callback(); }};
    const window = {location: {href: '/webmail/', loadedAgain: 0, reload() { this.loadedAgain += 1; }}};
    if (sessionStorage) window.sessionStorage = sessionStorage;
    const sandbox = {
        app: {filter() {}, directive(name, parts) { directives[name] = Array.isArray(parts) ? parts.at(-1) : parts; },
              controller(name, parts) { controller = parts.at(-1); }},
        getCookie: name => name === 'csrftoken' ? 'the-csrf-token' : '',
        PNotify: function(note) { notes.push(note); }, console,
        document: {getElementById: () => ({innerHTML: ''}), execCommand() {},
                   // A form the page builds and submits (the attachment download).
                   createElement: tag => ({tag, fields: {}, appendChild(input) { this.fields[input.name] = input.value; },
                                           submit() { forms.push(this); }}),
                   body: {appendChild() {}, removeChild() {}}},
        window, setInterval: () => 1, clearInterval() {},
        setTimeout: callback => { callback(); return 1; }, clearTimeout() {},
        angular: {identity: value => value, copy: value => JSON.parse(JSON.stringify(value))},
        FormData: class { constructor() { this.fields = []; } append(name, value) { this.fields.push([name, value]); } },
    };
    // A clock the test moves, where one is given.
    if (clock) sandbox.Date = class extends Date { static now() { return clock.now; } };
    vm.runInNewContext(source, sandbox);
    const http = {post(url, payload, config) {
        const request = {url, payload, config};
        requests.push(request);
        return {then(success, failure) {
            request.answer = data => success({data});
            request.fail = status => failure({status});
        }};
    }};
    controller(scope, http, {trustAsHtml: value => value}, callback => callback());
    scope.currentEmail = 'user@example.com';
    const sent = () => requests.filter(request => request.url === URL);
    return {scope, requests, sent, window, http, directives, notes, forms};
}

const ENDED = {error_message: 'This request need session.', errorMessage: 'This request need session.'};

function fill(scope, current, next, confirm) {
    scope.passwordForm.current = current;
    scope.passwordForm.next = next;
    scope.passwordForm.confirm = confirm === undefined ? next : confirm;
}

test('sends the three passwords, the CSRF token and the mailbox the page shows', () => {
    const p = page();
    fill(p.scope, ' old one ', 'new-password 2');
    p.scope.changePassword();

    assert.equal(p.sent().length, 1);
    const request = p.sent()[0];
    assert.deepEqual(Object.keys(request.payload).sort(),
        ['confirmPassword', 'currentPassword', 'fromAccount', 'newPassword']);
    // The server changes the signed-in mailbox only; a page showing another
    // one (left open from an earlier sign-in) is refused by this name.
    assert.equal(request.payload.fromAccount, 'user@example.com');
    assert.equal(request.payload.currentPassword, ' old one ');
    assert.equal(request.payload.newPassword, 'new-password 2');
    assert.equal(request.payload.confirmPassword, 'new-password 2');
    assert.equal(request.config.headers['X-CSRFToken'], 'the-csrf-token');
    assert.equal(p.scope.passwordBusy, true);
});

test('an incomplete form is not sent', () => {
    for (const [current, next, confirm] of [['', 'new-password 2', 'new-password 2'],
        ['old', '', ''], ['old', 'new-password 2', '']]) {
        const p = page();
        fill(p.scope, current, next, confirm);
        p.scope.changePassword();
        assert.equal(p.sent().length, 0);
        assert.equal(p.scope.passwordResult, 'missing');
    }
});

test('two different new passwords are not sent', () => {
    const p = page();
    fill(p.scope, 'old', 'new-password 2', 'new-password 3');
    p.scope.changePassword();

    assert.equal(p.sent().length, 0);
    assert.equal(p.scope.passwordResult, 'mismatch');
    assert.equal(p.scope.passwordForm.current, 'old');
});

test('a second click while the first is on its way sends nothing more', () => {
    const p = page();
    fill(p.scope, 'old', 'new-password 2');
    p.scope.changePassword();
    p.scope.changePassword();

    assert.equal(p.sent().length, 1);
});

for (const code of ['changed', 'relogin', 'wrong', 'locked', 'short', 'long', 'characters', 'same', 'signin', 'failed']) {
    test('after the answer "' + code + '" the fields are empty and the page shows it', () => {
        const p = page();
        fill(p.scope, 'old', 'new-password 2');
        p.scope.changePassword();
        p.sent()[0].answer({status: code === 'changed' || code === 'relogin' ? 1 : 0, code});

        assert.equal(p.scope.passwordResult, code);
        assert.deepEqual({...p.scope.passwordForm}, {current: '', next: '', confirm: ''});
        assert.equal(p.scope.passwordBusy, false);
    });
}

test('an answer from the session check (no code) reads as signed out', () => {
    const p = page();
    fill(p.scope, 'old', 'new-password 2');
    p.scope.changePassword();
    p.sent()[0].answer({error_message: 'This request need session.'});

    assert.equal(p.scope.passwordResult, 'signin');
});

test('a refused CSRF token asks for a reload, any other failure for another try', () => {
    for (const [status, shown] of [[403, 'reload'], [500, 'failed'], [0, 'failed']]) {
        const p = page();
        fill(p.scope, 'old', 'new-password 2');
        p.scope.changePassword();
        p.sent()[0].fail(status);

        assert.equal(p.scope.passwordResult, shown);
        assert.deepEqual({...p.scope.passwordForm}, {current: '', next: '', confirm: ''});
        assert.equal(p.scope.passwordBusy, false);
    }
});

test('leaving the settings page empties the form', () => {
    const p = page();
    fill(p.scope, 'old', 'new-password 2');
    p.scope.passwordResult = 'wrong';
    p.scope.setView('list');

    assert.deepEqual({...p.scope.passwordForm}, {current: '', next: '', confirm: ''});
    assert.equal(p.scope.passwordResult, '');
});

test('the passwords are never put anywhere but the request', () => {
    const p = page();
    fill(p.scope, 'old-secret-current', 'new-secret-next');
    p.scope.changePassword();
    p.sent()[0].answer({status: 1, code: 'changed'});

    const kept = JSON.stringify(p.scope, (key, value) => typeof value === 'function' ? undefined : value);
    assert.doesNotMatch(kept, /old-secret-current|new-secret-next/);
});

test('a mailbox page whose sign-in has ended goes to the sign-in page', () => {
    const p = page();
    p.scope.mailboxSignIn = true;
    p.scope.loadFolders();
    p.requests[0].answer(ENDED);

    assert.equal(p.window.location.href, '/webmail/login');
    // The answer is not handed on as if it were the list of folders.
    assert.equal(p.scope.folders.length, 0);
    assert.equal(p.requests.length, 1);
});

test('the panel\'s own webmail page loads itself again, once', () => {
    // Its panel login ran out, or a mailbox sign-in made in the same browser
    // has ended: the page load settles either.
    const tab = tabStorage();
    const p = page(tab);
    p.scope.loadFolders(false);
    p.scope.loadFolders(false);
    p.requests[0].answer(ENDED);
    p.requests[1].answer(ENDED);

    assert.equal(p.window.location.loadedAgain, 1);
    assert.equal(p.window.location.href, '/webmail/');

    // The page it loaded gets the same answer straight away: no second load.
    const again = page(tab);
    again.scope.loadFolders(false);
    again.requests[0].answer(ENDED);

    assert.equal(again.window.location.loadedAgain, 0);
});

test('after a minute the panel\'s page may load itself again', () => {
    const tab = tabStorage();
    const clock = {now: 1800000000000};
    const first = page(tab, clock);
    first.scope.loadFolders(false);
    first.requests[0].answer(ENDED);
    assert.equal(first.window.location.loadedAgain, 1);

    clock.now += 59000;
    const soon = page(tab, clock);
    soon.scope.loadFolders(false);
    soon.requests[0].answer(ENDED);
    assert.equal(soon.window.location.loadedAgain, 0);

    clock.now += 2000;
    const later = page(tab, clock);
    later.scope.loadFolders(false);
    later.requests[0].answer(ENDED);
    assert.equal(later.window.location.loadedAgain, 1);
});

test('the panel\'s page stays and says so while a message is being written; no reload where nothing can be kept', () => {
    const writing = page(tabStorage());
    writing.scope.viewMode = 'compose';
    writing.scope.loadFolders(false);
    writing.requests[0].answer(ENDED);

    assert.equal(writing.window.location.loadedAgain, 0);
    assert.equal(writing.scope.signInEnded, true);
    // Opened again in another tab: this page's calls are answered again.
    writing.scope.loadFolders(false);
    writing.requests[1].answer({status: 1, folders: []});
    assert.equal(writing.scope.signInEnded, false);
    // Back on the list, the page loads itself again as usual.
    writing.scope.viewMode = 'list';
    writing.scope.loadFolders(false);
    writing.requests.at(-1).answer(ENDED);
    assert.equal(writing.window.location.loadedAgain, 1);

    const bare = page();
    bare.scope.loadFolders(false);
    bare.requests[0].answer(ENDED);

    assert.equal(bare.window.location.loadedAgain, 0);
    assert.equal(bare.window.location.href, '/webmail/');
});

test('a mailbox page stays while a message is being written, and says the sign-in has ended', () => {
    const p = page(tabStorage());
    p.scope.mailboxSignIn = true;
    p.scope.viewMode = 'compose';
    p.scope.loadFolders(false);
    p.requests[0].answer(ENDED);

    assert.equal(p.window.location.href, '/webmail/');
    assert.equal(p.window.location.loadedAgain, 0);
    assert.equal(p.scope.signInEnded, true);

    // Signed in again in another tab: this page's calls are answered again.
    p.scope.loadFolders(false);
    p.requests[1].answer({status: 1, folders: []});

    assert.equal(p.scope.signInEnded, false);

    // Back on the list, an ended sign-in sends the page away as usual.
    p.scope.viewMode = 'list';
    p.scope.loadFolders(false);
    p.requests.at(-1).answer(ENDED);

    assert.equal(p.window.location.href, '/webmail/login');
});

test('sending a message from an ended sign-in keeps the message on the page', () => {
    const p = page();
    p.scope.mailboxSignIn = true;
    p.scope.viewMode = 'compose';
    p.scope.compose.to = 'someone@example.net';
    p.scope.compose.subject = 'kept';
    p.scope.sendMessage();
    const send = p.requests.find(request => request.url === '/webmail/api/sendMessage');
    send.answer(ENDED);

    assert.equal(p.window.location.href, '/webmail/');
    assert.equal(p.scope.signInEnded, true);
    assert.equal(p.scope.viewMode, 'compose');
    assert.equal(p.scope.compose.subject, 'kept');
    assert.equal(p.scope.sending, false);
    // The notice on the page says it in words: the panel's own sentence is
    // not shown beside it.
    assert.deepEqual(p.notes, []);
});

test('any other refusal to send is shown as before', () => {
    const p = page();
    p.scope.mailboxSignIn = true;
    p.scope.viewMode = 'compose';
    p.scope.compose.to = 'someone@example.net';
    p.scope.sendMessage();
    p.requests.find(request => request.url === '/webmail/api/sendMessage')
        .answer({status: 0, error_message: 'No recipients.'});

    assert.deepEqual(p.notes.map(note => [note.type, note.text]), [['error', 'No recipients.']]);
    assert.equal(p.scope.viewMode, 'compose');
});

// Every call says which mailbox the page shows: the server refuses a call for
// a mailbox this browser is no longer signed in to.
test('a message is sent, and a draft kept, under the mailbox the page shows', () => {
    const p = page();
    p.scope.viewMode = 'compose';
    p.scope.compose.to = 'someone@example.net';
    p.scope.sendMessage();
    p.scope.saveDraft();

    const send = p.requests.find(request => request.url === '/webmail/api/sendMessage');
    assert.deepEqual(send.payload.fields.filter(field => field[0] === 'fromAccount'),
        [['fromAccount', 'user@example.com']]);
    const draft = p.requests.find(request => request.url === '/webmail/api/saveDraft');
    assert.equal(draft.payload.fromAccount, 'user@example.com');
});

test('an attachment is asked for under the mailbox the page shows', () => {
    const p = page();
    p.scope.currentFolder = 'INBOX';
    p.scope.openMsg = {uid: 7};
    p.scope.downloadAttachment({part_id: '2'});

    assert.equal(p.forms.length, 1);
    assert.equal(p.forms[0].action, '/webmail/api/getAttachment');
    assert.deepEqual(p.forms[0].fields, {folder: 'INBOX', uid: 7, partId: '2',
        fromAccount: 'user@example.com', csrfmiddlewaretoken: 'the-csrf-token'});
});

test('contacts are searched under the mailbox the page shows', () => {
    const p = page();
    const typed = {on(name, handler) { this[name] = handler; }, val: () => 'first@example.net, som'};
    p.directives.wmAutocomplete(p.http).link({currentEmail: 'user@example.com'}, typed, {});
    typed.input();

    const search = p.requests.find(request => request.url === '/webmail/api/searchContacts');
    assert.deepEqual({...search.payload}, {query: 'som', fromAccount: 'user@example.com'});
    assert.equal(search.config.headers['X-CSRFToken'], 'the-csrf-token');
});

test('the page stays while its own password change is on its way, and leaves after it', () => {
    const p = page();
    p.scope.mailboxSignIn = true;
    fill(p.scope, 'old', 'new-password 2');
    p.scope.changePassword();
    p.scope.loadFolders();
    p.requests.find(request => request.url !== URL).answer(ENDED);

    assert.equal(p.window.location.href, '/webmail/');

    p.sent()[0].answer({status: 1, code: 'changed'});
    p.scope.loadFolders();
    p.requests.at(-1).answer(ENDED);

    assert.equal(p.window.location.href, '/webmail/login');
});

test('a call sent before the page changed its own password does not send it away', () => {
    // It went out with the key the browser had before the change, and is
    // answered after the change is.
    for (const answer of [request => request.answer({status: 1, code: 'changed'}),
        request => request.answer({status: 0, code: 'wrong'}), request => request.fail(500)]) {
        const p = page();
        p.scope.mailboxSignIn = true;
        p.scope.loadFolders(false);                 // sent before the form
        fill(p.scope, 'old', 'new-password 2');
        p.scope.changePassword();
        p.scope.loadFolders(false);                 // sent while the change is on its way
        answer(p.sent()[0]);
        const [before, beside] = p.requests.filter(request => request.url !== URL);
        before.answer(ENDED);
        beside.answer(ENDED);

        assert.equal(p.window.location.href, '/webmail/');

        // A call sent after the change was answered is judged as any other.
        p.scope.loadFolders(false);
        p.requests.at(-1).answer(ENDED);

        assert.equal(p.window.location.href, '/webmail/login');
    }
});

test('every other answer is handed on and the page stays', () => {
    for (const answer of [{status: 1, folders: [{name: 'INBOX'}]},
        {status: 0, error_message: 'Mailbox session expired.'}, {status: 0}, null]) {
        const p = page();
        p.scope.mailboxSignIn = true;
        p.scope.loadFolders(false);
        if (answer === null) p.requests[0].fail(500); else p.requests[0].answer(answer);

        assert.equal(p.window.location.href, '/webmail/');
        assert.equal(JSON.stringify(p.scope.folders),
            JSON.stringify((answer && answer.folders) || []));
    }
});
