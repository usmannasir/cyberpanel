/* CyberPanel Webmail - AngularJS Controller */

app.filter('fileSize', function() {
    return function(bytes) {
        if (!bytes || bytes === 0) return '0 B';
        var k = 1024;
        var sizes = ['B', 'KB', 'MB', 'GB'];
        var i = Math.floor(Math.log(bytes) / Math.log(k));
        return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
    };
});

app.filter('wmDate', function() {
    return function(dateStr) {
        if (!dateStr) return '';
        try {
            var d = new Date(dateStr);
            var now = new Date();
            if (d.toDateString() === now.toDateString()) {
                return d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
            }
            if (d.getFullYear() === now.getFullYear()) {
                return d.toLocaleDateString([], {month: 'short', day: 'numeric'});
            }
            return d.toLocaleDateString([], {year: 'numeric', month: 'short', day: 'numeric'});
        } catch(e) {
            return dateStr;
        }
    };
});

// A message is written by somebody outside. The server has cleaned it already. It is
// read once more here with this browser's own parser, in a document that is never
// shown, and only the elements, attributes and addresses below are written out again.
// Keep the two lists equal to SAFE_TAGS and SAFE_ATTRS in services/email_parser.py.
var wmMessageMarkup = (function() {
    var ELEMENTS = ('a abbr b blockquote br caption cite code col colgroup dd del details div dl dt ' +
        'em figcaption figure h1 h2 h3 h4 h5 h6 hr i img ins li mark ol p pre q s small span strong ' +
        'sub summary sup table tbody td tfoot th thead tr u ul wbr font center big').split(' ');
    var ATTRIBUTES = ('href src alt title width height colspan rowspan cellpadding cellspacing border ' +
        'align valign bgcolor color size face dir lang start type target rel').split(' ');
    var EMPTY_ELEMENTS = ['br', 'col', 'hr', 'img', 'wbr'];
    var HTML_NAMESPACE = 'http://www.w3.org/1999/xhtml';

    function escape(value) {
        return String(value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // Whole web and mail addresses only: a relative one would point into the panel.
    function linkAddress(value) {
        return /^(https?:\/\/[^\/\\]|mailto:)/i.test(value) ? value : '';
    }

    function pictureAddress(value) {
        return /^(\/webmail\/api\/proxyImage\?url=[\w=-]+$|cid:)/i.test(value) ? value : '';
    }

    // The attributes of an element that are kept, each with its value.
    function kept(element, name) {
        var list = [];
        ATTRIBUTES.forEach(function(attribute) {
            // Where a link opens is decided below, for every link.
            if (attribute === 'target' || attribute === 'rel') return;
            if (!element.hasAttribute(attribute)) return;
            var value = element.getAttribute(attribute);
            if (attribute === 'href') value = name === 'a' ? linkAddress(value) : '';
            if (attribute === 'src') value = name === 'img' ? pictureAddress(value) : '';
            if (!value && (attribute === 'href' || attribute === 'src')) return;
            list.push([attribute, value]);
            if (attribute === 'href') list.push(['target', '_blank'], ['rel', 'noopener noreferrer']);
        });
        return list;
    }

    function attributes(element, name) {
        return kept(element, name).map(function(pair) {
            return ' ' + pair[0] + '="' + escape(pair[1]) + '"';
        }).join('');
    }

    // The name of an element that is kept, or nothing.
    function elementName(node) {
        if (node.nodeType !== 1 || node.namespaceURI !== HTML_NAMESPACE) return '';
        var name = String(node.localName).toLowerCase();
        return ELEMENTS.indexOf(name) === -1 ? '' : name;
    }

    function content(node) {
        var written = '';
        for (var child = node.firstChild; child; child = child.nextSibling) {
            if (child.nodeType === 3) {
                written += escape(child.nodeValue);
                continue;
            }
            var name = elementName(child);
            if (!name) continue;
            written += '<' + name + attributes(child, name) + '>';
            if (EMPTY_ELEMENTS.indexOf(name) === -1) written += content(child) + '</' + name + '>';
        }
        return written;
    }

    // A picture that is on the screen, drawn once more: it is not asked for again.
    function pictureCopy(image) {
        if (!image.complete || !image.naturalWidth) {
            return document.createTextNode(image.getAttribute('alt') || '');
        }
        var canvas = document.createElement('canvas');
        var part = Math.min(1, 2000 / Math.max(image.naturalWidth, image.naturalHeight));
        canvas.width = Math.max(1, Math.round(image.naturalWidth * part));
        canvas.height = Math.max(1, Math.round(image.naturalHeight * part));
        canvas.style.width = image.width + 'px';
        canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
        return canvas;
    }

    // The same elements, attributes and text as above, each made by itself: nothing is read
    // as markup.
    function copy(node, target) {
        for (var child = node.firstChild; child; child = child.nextSibling) {
            if (child.nodeType === 3) {
                target.appendChild(document.createTextNode(child.nodeValue));
                continue;
            }
            var name = elementName(child);
            if (!name) continue;
            if (name === 'img') {
                target.appendChild(pictureCopy(child));
                continue;
            }
            var made = document.createElement(name);
            kept(child, name).forEach(function(pair) { made.setAttribute(pair[0], pair[1]); });
            target.appendChild(made);
            copy(child, made);
        }
    }

    return {
        elements: ELEMENTS,
        attributes: ATTRIBUTES,
        escape: escape,
        content: content,
        copy: copy,
        clean: function(html) {
            return content(new DOMParser().parseFromString(String(html || ''), 'text/html').body);
        }
    };
})();

// Shows a message in a frame of its own in which no script runs, whatever the message
// holds: the frame's sandbox does not allow scripts and its policy names no source for
// them. The frame keeps the panel's origin so that the pictures, which come through the
// signed-in picture proxy, load and the panel can fit the frame to the message.
app.directive('wmMessageFrame', function() {
    var SANDBOX = 'allow-same-origin allow-popups allow-popups-to-escape-sandbox';
    // Black on white in every theme, and the address after each link.
    var PAPER = '.message, .message * { color: #000 !important; background: transparent !important; }' +
        'canvas { max-width: 100%; height: auto; }' +
        'a[href]:after { content: " (" attr(href) ")"; }' +
        'tr, canvas, blockquote { break-inside: avoid; }';

    function cssValue(value, otherwise) {
        value = String(value || '').trim();
        return value && !/[<>{};@\\]/.test(value) ? value : otherwise;
    }

    function styles(element, page) {
        var pane = window.getComputedStyle(element);
        function theme(name, otherwise) {
            return cssValue(pane.getPropertyValue(name), otherwise);
        }
        return 'html { overflow: auto; }' +
            page + ' { display: flow-root; margin: 0; word-wrap: break-word; overflow-wrap: break-word;' +
            ' color: ' + cssValue(pane.color, '#222') + ';' +
            ' font-family: ' + cssValue(pane.fontFamily, 'sans-serif') + ';' +
            ' font-size: ' + cssValue(pane.fontSize, '14px') + ';' +
            ' line-height: ' + cssValue(pane.lineHeight, '1.6') + '; }' +
            'a { color: ' + theme('--accent-color', '#1d4ed8') + '; }' +
            'img { max-width: 100%; height: auto; }' +
            'blockquote { border-left: 3px solid ' + theme('--border-color', '#ddd') + ';' +
            ' margin: 8px 0; padding: 4px 12px; color: ' + theme('--text-secondary', '#666') + '; }' +
            'pre { white-space: pre-wrap; word-wrap: break-word; margin: 0 0 10px; padding: 12px;' +
            ' border-radius: 8px; font-size: 13px; background: ' + theme('--bg-primary', '#f5f5f5') + '; }';
    }

    function page(message, css) {
        var origin = /^https?:\/\/[\w.-]+(:\d+)?$/.test(window.location.origin) ? ' ' + window.location.origin : '';
        return '<!DOCTYPE html><html><head><meta charset="utf-8">' +
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\'' + origin +
            '; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">' +
            '<style id="wm-message-style">' + css + '</style></head><body>' +
            (message.body_html ? wmMessageMarkup.clean(message.body_html)
                : '<pre>' + wmMessageMarkup.escape(message.body_text || '') + '</pre>') +
            '</body></html>';
    }

    return {
        restrict: 'A',
        link: function(scope, element, attrs) {
            var host = element[0], frame = null, sheet = null, timers = [], observers = [];

            function fit() {
                var shown = frame && frame.contentDocument;
                if (!shown || !shown.body) return;
                var height = Math.ceil(shown.body.getBoundingClientRect().height);
                // Room for the bar under a message that is wider than the pane.
                if (shown.documentElement.scrollWidth > shown.documentElement.clientWidth) height += 18;
                if (height > 0) frame.style.height = height + 'px';
            }

            function restyle() {
                var shown = frame && frame.contentDocument;
                var style = shown && shown.getElementById('wm-message-style');
                if (!style) return;
                style.textContent = styles(host, 'body');
                fit();
            }

            function removeSheet() {
                if (sheet && sheet.parentNode) sheet.parentNode.removeChild(sheet);
                sheet = null;
            }

            // A frame goes to the printer as tall as it is on the screen, although a pane on paper
            // is narrower, and it is cut in the middle of a line where a page ends. So for the time
            // of printing the message stands beside its frame once more; webmail.css shows the frame
            // on the screen and the sheet on paper.
            function addSheet() {
                removeSheet();
                var shown = frame && frame.contentDocument;
                if (!shown || !shown.body || !frame.attachShadow) return;
                sheet = document.createElement('div');
                sheet.className = 'wm-message-sheet';
                var root = sheet.attachShadow({mode: 'open'});
                var style = document.createElement('style'), message = document.createElement('div');
                style.textContent = styles(host, '.message') + PAPER;
                message.className = 'message';
                wmMessageMarkup.copy(shown.body, message);
                root.appendChild(style);
                root.appendChild(message);
                host.appendChild(sheet);
            }

            function clear() {
                removeSheet();
                timers.forEach(function(timer) { clearTimeout(timer); });
                timers = [];
                if (frame && frame.parentNode) frame.parentNode.removeChild(frame);
                frame = null;
            }

            function show(message) {
                clear();
                if (!message) return;
                frame = document.createElement('iframe');
                frame.className = 'wm-message-frame';
                frame.title = 'Message';
                frame.setAttribute('sandbox', SANDBOX);
                // "load" waits for the pictures; the text is measured before that.
                frame.addEventListener('load', fit);
                timers = [50, 250, 1000, 3000].map(function(delay) { return setTimeout(fit, delay); });
                frame.srcdoc = page(message, styles(host, 'body'));
                host.appendChild(frame);
            }

            scope.$watch(attrs.wmMessageFrame, show);
            window.addEventListener('resize', fit);
            window.addEventListener('beforeprint', addSheet);
            window.addEventListener('afterprint', removeSheet);
            if (window.ResizeObserver) {
                var width = 0;
                observers.push(new window.ResizeObserver(function() {
                    if (host.clientWidth === width) return;
                    width = host.clientWidth;
                    timers.push(setTimeout(fit, 0));
                }));
                observers[0].observe(host);
            }
            if (window.MutationObserver) {
                var theme = new window.MutationObserver(restyle);
                theme.observe(document.documentElement, {
                    attributes: true, attributeFilter: ['class', 'data-theme', 'data-color-scheme']
                });
                observers.push(theme);
            }
            scope.$on('$destroy', function() {
                window.removeEventListener('resize', fit);
                window.removeEventListener('beforeprint', addSheet);
                window.removeEventListener('afterprint', removeSheet);
                observers.forEach(function(observer) { observer.disconnect(); });
                clear();
            });
        }
    };
});

app.directive('wmAutocomplete', ['$http', function($http) {
    return {
        restrict: 'A',
        link: function(scope, element, attrs) {
            var dropdown = null;
            var debounce = null;

            element.on('input', function() {
                var val = element.val();
                var lastComma = val.lastIndexOf(',');
                var query = lastComma >= 0 ? val.substring(lastComma + 1).trim() : val.trim();

                if (query.length < 2) {
                    hideDropdown();
                    return;
                }

                clearTimeout(debounce);
                debounce = setTimeout(function() {
                    $http.post('/webmail/api/searchContacts', {
                        query: query, fromAccount: scope.currentEmail || ''
                    }, {
                        headers: {'X-CSRFToken': getCookie('csrftoken')}
                    }).then(function(resp) {
                        if (resp.data.status === 1 && resp.data.contacts.length > 0) {
                            showDropdown(resp.data.contacts, val, lastComma);
                        } else {
                            hideDropdown();
                        }
                    });
                }, 300);
            });

            function showDropdown(contacts, currentVal, lastComma) {
                hideDropdown();
                dropdown = document.createElement('div');
                dropdown.className = 'wm-autocomplete-dropdown';
                contacts.forEach(function(c) {
                    var item = document.createElement('div');
                    item.className = 'wm-autocomplete-item';
                    item.textContent = c.display_name ? c.display_name + ' <' + c.email_address + '>' : c.email_address;
                    item.addEventListener('click', function() {
                        var prefix = lastComma >= 0 ? currentVal.substring(0, lastComma + 1) + ' ' : '';
                        var newVal = prefix + c.email_address + ', ';
                        element.val(newVal);
                        element.triggerHandler('input');
                        scope.$apply(function() {
                            scope.$eval(attrs.ngModel + ' = "' + newVal.replace(/"/g, '\\"') + '"');
                        });
                        hideDropdown();
                    });
                    dropdown.appendChild(item);
                });
                element[0].parentNode.style.position = 'relative';
                element[0].parentNode.appendChild(dropdown);
            }

            function hideDropdown() {
                if (dropdown && dropdown.parentNode) {
                    dropdown.parentNode.removeChild(dropdown);
                }
                dropdown = null;
            }

            element.on('blur', function() {
                setTimeout(hideDropdown, 200);
            });
        }
    };
}]);

// Handle native file drags on the whole composer, including its editable body.
app.directive('wmFileDrop', function() {
    return {
        restrict: 'A',
        link: function(scope, element) {
            var depth = 0;
            function isFileDrag(event) {
                var transfer = (event.originalEvent || event).dataTransfer;
                return transfer && (Array.prototype.indexOf.call(transfer.types || [], 'Files') >= 0 ||
                    (transfer.files && transfer.files.length > 0));
            }
            function reset() {
                depth = 0;
                element.removeClass('wm-drag-over');
            }
            function enter(event) {
                if (!isFileDrag(event)) return;
                event.preventDefault();
                depth++;
                element.addClass('wm-drag-over');
            }
            function over(event) {
                if (!isFileDrag(event)) return;
                event.preventDefault();
                (event.originalEvent || event).dataTransfer.dropEffect = 'copy';
            }
            function leave(event) {
                if (!isFileDrag(event)) return;
                event.preventDefault();
                if (--depth <= 0) reset();
            }
            function drop(event) {
                reset();
                if (!isFileDrag(event)) return;
                event.preventDefault();
                event.stopPropagation();
                scope.addFiles((event.originalEvent || event).dataTransfer.files);
            }
            element.on('dragenter', enter);
            element.on('dragover', over);
            element.on('dragleave', leave);
            element.on('drop', drop);
            scope.$on('$destroy', function() {
                element.off('dragenter', enter);
                element.off('dragover', over);
                element.off('dragleave', leave);
                element.off('drop', drop);
            });
        }
    };
});

app.directive('wmSignatureEditor', function() {
    return {
        restrict: 'A',
        require: 'ngModel',
        link: function(scope, element, attrs, model) {
            // Saved values have been sanitized by the settings API.
            model.$render = function() { element.html(model.$viewValue || ''); };
            function read() {
                scope.$evalAsync(function() { model.$setViewValue(element.html()); });
            }
            function paste(event) {
                event.preventDefault();
                var clipboard = (event.originalEvent || event).clipboardData;
                if (clipboard) {
                    // Never insert untrusted clipboard HTML into the live document.
                    document.execCommand('insertText', false, clipboard.getData('text/plain'));
                    read();
                }
            }
            function drop(event) { event.preventDefault(); }
            element.on('input blur', read);
            element.on('paste', paste);
            element.on('drop', drop);
            scope.$on('$destroy', function() {
                element.off('input blur', read);
                element.off('paste', paste);
                element.off('drop', drop);
            });
        }
    };
});

app.controller('webmailCtrl', ['$scope', '$http', '$sce', '$timeout', '$interval', function($scope, $http, $sce, $timeout, $interval) {

    // ── State ────────────────────────────────────────────────
    $scope.currentEmail = '';
    $scope.managedAccounts = [];
    $scope.folders = [];
    $scope.currentFolder = 'INBOX';
    $scope.deletingMessages = false;
    $scope.movingMessages = false;
    $scope.messages = [];
    $scope.currentPage = 1;
    $scope.totalPages = 1;
    $scope.totalMessages = 0;
    $scope.perPage = 25;
    $scope.openMsg = null;
    $scope.viewMode = 'list';  // list, read, compose, contacts, rules, settings
    $scope.loading = false;
    $scope.sending = false;
    $scope.searchQuery = '';
    $scope.selectAll = false;
    $scope.showMoveDropdown = false;
    $scope.moveTarget = '';
    $scope.showBcc = false;

    // Compose
    $scope.compose = {to: '', cc: '', bcc: '', subject: '', body: '', files: [], inReplyTo: '', references: ''};

    // Contacts
    $scope.contacts = [];
    $scope.filteredContacts = [];
    $scope.contactSearch = '';
    $scope.editingContact = null;

    // Rules
    $scope.sieveRules = [];
    $scope.editingRule = null;

    // Settings
    $scope.wmSettings = {};
    $scope.safeSignatureHtml = '';

    // Draft auto-save
    var draftTimer = null;
    var inboxRefreshTimer = null;
    var messageRequest = 0;
    var openRequest = 0;

    function messageContext() {
        return {folder: $scope.currentFolder, account: $scope.currentEmail};
    }

    function currentMessageContext(context) {
        return context && context.folder === $scope.currentFolder && context.account === $scope.currentEmail;
    }

    function bindMessageContext(messages, context) {
        messages.forEach(function(msg) { msg._webmailContext = context; });
        return messages;
    }

    function selectedMessageContext(msg) {
        return msg && currentMessageContext(msg._webmailContext);
    }

    // ── Helper ───────────────────────────────────────────────
    function apiCall(url, data, callback, errback) {
        var config = {headers: {'X-CSRFToken': getCookie('csrftoken')}};
        var payload = data || {};
        // Always send current account so backend uses the right email
        if ($scope.currentEmail && !payload.fromAccount) {
            payload.fromAccount = $scope.currentEmail;
        }
        var sentUnder = signInKeys;
        $http.post(url, payload, config).then(function(resp) {
            if (mailboxSignInEnded(resp.data, sentUnder)) return;
            if (callback) callback(resp.data);
        }, function(err) {
            console.error('API error:', url, err);
            if (errback) errback(err);
        });
    }

    // A mailbox sign-in that has ended (its password was changed in another
    // browser or in the panel, or it ran out) is answered by the panel's
    // session check instead of webmail.  So is a page whose mailbox is not
    // the one this browser is signed in to now.  The page then goes to the
    // sign-in page rather than stay open on a mailbox it can no longer read.
    //
    // Not for a call that was on its way while this page changed its own
    // password: the change gives the browser a new key, a call sent before
    // that arrived carries the old one and is answered the same way, and the
    // sign-in goes on.  signInKeys counts the answers to this page's own
    // password changes, so such a call is known by the count it was sent under.
    //
    // Not while a message is being written either: leaving would lose it.
    // The page stays and says that the sign-in has ended; signing in again in
    // another tab brings the sign-in back for this page too.
    var signInKeys = 0;
    var leaving = false;

    function refusedForSignIn(data) {
        return !!data && data.error_message === 'This request need session.';
    }

    function mailboxSignInEnded(data, sentUnder) {
        if (!refusedForSignIn(data)) {
            if ($scope.signInEnded && data && data.status === 1) $scope.signInEnded = false;
            return false;
        }
        if (!$scope.mailboxSignIn) return panelLoginEnded();
        if ($scope.passwordBusy || sentUnder !== signInKeys) return false;
        if ($scope.viewMode === 'compose') {
            $scope.signInEnded = true;
            return false;
        }
        leaving = true;
        window.location.href = '/webmail/login';
        return true;
    }

    // The panel's own webmail page gets the same answer when its panel login
    // has run out, and while a mailbox sign-in made in the same browser has
    // ended.  Loading the page again settles both: it goes to the panel's
    // sign-in page, or opens the panel's webmail again.  Once a minute at
    // most.  While a message is being written the page stays and says so.
    function panelLoginEnded() {
        if (leaving) return false;
        if ($scope.viewMode === 'compose') {
            $scope.signInEnded = true;
            return false;
        }
        try {
            var kept = window.sessionStorage;
            var last = parseInt(kept.getItem('webmailLoadedAgain') || '0', 10);
            if (Date.now() - last < 60000) return false;
            kept.setItem('webmailLoadedAgain', String(Date.now()));
        } catch (e) {
            return false;
        }
        leaving = true;
        window.location.reload();
        return true;
    }

    function notify(msg, type) {
        new PNotify({title: type === 'error' ? 'Error' : 'Webmail', text: msg, type: type || 'success'});
    }

    // ── Init ─────────────────────────────────────────────────
    $scope.init = function() {
        // Try SSO first
        apiCall('/webmail/api/sso', {}, function(data) {
            if (data.status === 1) {
                $scope.currentEmail = data.email;
                $scope.managedAccounts = data.accounts || [];
                $scope.loadFolders();
                $scope.loadSettings();
                startInboxRefresh();
            } else {
                notify(data.error_message || 'No email accounts found. Create an email account first or use the standalone login.', 'error');
            }
        });
    };

    function startInboxRefresh() {
        if (inboxRefreshTimer) return;
        inboxRefreshTimer = $interval(function() {
            var tabVisible = !document.hidden;
            var hasSelection = $scope.messages.some(function(msg) { return msg.selected; });
            if (tabVisible && $scope.viewMode === 'list' && $scope.currentFolder === 'INBOX' &&
                    $scope.currentPage === 1 && !$scope.loading && !hasSelection) {
                $scope.loadMessages();
                $scope.loadFolders(false);
            }
        }, 30000);
    }

    $scope.$on('$destroy', function() {
        if (inboxRefreshTimer) $interval.cancel(inboxRefreshTimer);
    });

    $scope.logoutStandalone = function() {
        apiCall('/webmail/api/logout', {}, function() {
            window.location.href = '/webmail/login';
        });
    };

    // ── Account Switching ────────────────────────────────────
    $scope.switchAccount = function() {
        var newEmail = $scope.currentEmail;
        if (!newEmail) return;

        // Reset view state immediately
        $scope.currentFolder = 'INBOX';
        $scope.currentPage = 1;
        $scope.openMsg = null;
        $scope.viewMode = 'list';
        $scope.messages = [];
        messageRequest++;
        openRequest++;
        $scope.contacts = [];
        $scope.filteredContacts = [];
        $scope.sieveRules = [];
        $scope.wmSettings = {};
        $scope.safeSignatureHtml = '';

        apiCall('/webmail/api/switchAccount', {email: newEmail}, function(data) {
            if (data.status === 1) {
                $scope.loadFolders();
                $scope.loadSettings();
            } else {
                notify(data.error_message || 'Failed to switch account', 'error');
                console.error('switchAccount failed:', data);
            }
        }, function(err) {
            notify('Failed to switch account: ' + (err.status || 'unknown error'), 'error');
            console.error('switchAccount HTTP error:', err);
        });
    };

    // ── Folders ──────────────────────────────────────────────
    $scope.loadFolders = function(refreshMessages) {
        apiCall('/webmail/api/listFolders', {}, function(data) {
            if (data.status === 1) {
                $scope.folders = data.folders;
                if (refreshMessages !== false) $scope.loadMessages();
            } else {
                notify(data.error_message || 'Failed to load folders.', 'error');
            }
        });
    };

    $scope.selectFolder = function(name) {
        $scope.currentFolder = name;
        $scope.currentPage = 1;
        $scope.openMsg = null;
        $scope.viewMode = 'list';
        $scope.searchQuery = '';
        $scope.loadMessages();
    };

    $scope.getFolderIcon = function(folder) {
        // Use folder_type from backend if available (mapped from Dovecot folder names)
        var ftype = folder.folder_type || '';
        if (ftype === 'inbox') return 'fa-inbox';
        if (ftype === 'sent') return 'fa-paper-plane';
        if (ftype === 'drafts') return 'fa-file';
        if (ftype === 'trash') return 'fa-trash';
        if (ftype === 'junk') return 'fa-ban';
        if (ftype === 'archive') return 'fa-box-archive';
        // Fallback to name-based detection
        var n = (folder.display_name || folder.name || '').toLowerCase();
        if (n === 'inbox') return 'fa-inbox';
        if (n.indexOf('sent') >= 0) return 'fa-paper-plane';
        if (n.indexOf('draft') >= 0) return 'fa-file';
        if (n.indexOf('deleted') >= 0 || n.indexOf('trash') >= 0) return 'fa-trash';
        if (n.indexOf('junk') >= 0 || n.indexOf('spam') >= 0) return 'fa-ban';
        if (n.indexOf('archive') >= 0) return 'fa-box-archive';
        return 'fa-folder';
    };

    $scope.createFolder = function() {
        var name = prompt('Folder name:');
        if (!name) return;
        // Dovecot namespace: prefix with INBOX. and use . as separator
        if (name.indexOf('INBOX.') !== 0) {
            name = 'INBOX.' + name;
        }
        apiCall('/webmail/api/createFolder', {name: name}, function(data) {
            if (data.status === 1) {
                $scope.loadFolders();
                notify('Folder created.');
            } else {
                notify(data.error_message, 'error');
            }
        });
    };

    // ── Messages ─────────────────────────────────────────────
    $scope.loadMessages = function() {
        var context = messageContext();
        var request = ++messageRequest;
        $scope.loading = true;
        apiCall('/webmail/api/listMessages', {
            folder: context.folder,
            page: $scope.currentPage,
            perPage: $scope.perPage
        }, function(data) {
            if (request !== messageRequest || !currentMessageContext(context)) return;
            $scope.loading = false;
            if (data.status === 1) {
                $scope.messages = bindMessageContext(data.messages, context);
                $scope.totalMessages = data.total;
                $scope.totalPages = data.pages;
                $scope.selectAll = false;
            } else {
                notify(data.error_message || 'Failed to load messages.', 'error');
            }
        }, function() {
            if (request !== messageRequest || !currentMessageContext(context)) return;
            $scope.loading = false;
        });
    };

    $scope.prevPage = function() {
        if ($scope.currentPage > 1) {
            $scope.currentPage--;
            $scope.loadMessages();
        }
    };

    $scope.nextPage = function() {
        if ($scope.currentPage < $scope.totalPages) {
            $scope.currentPage++;
            $scope.loadMessages();
        }
    };

    $scope.searchMessages = function() {
        if (!$scope.searchQuery) {
            $scope.loadMessages();
            return;
        }
        var context = messageContext();
        var request = ++messageRequest;
        $scope.loading = true;
        apiCall('/webmail/api/searchMessages', {
            folder: context.folder,
            query: $scope.searchQuery
        }, function(data) {
            if (request !== messageRequest || !currentMessageContext(context)) return;
            if (data.status === 1 && data.uids && data.uids.length > 0) {
                // Keep the original folder/account while fetching search results.
                apiCall('/webmail/api/listMessages', {
                    folder: context.folder,
                    fromAccount: context.account,
                    page: 1,
                    perPage: data.uids.length,
                    uids: data.uids
                }, function(msgData) {
                    if (request !== messageRequest || !currentMessageContext(context)) return;
                    $scope.loading = false;
                    if (msgData.status === 1) {
                        $scope.messages = bindMessageContext(msgData.messages, context);
                        $scope.totalMessages = msgData.total;
                        $scope.totalPages = msgData.pages;
                    } else {
                        notify(msgData.error_message || 'Failed to load messages.', 'error');
                    }
                }, function() {
                    if (request === messageRequest && currentMessageContext(context)) $scope.loading = false;
                });
            } else {
                $scope.loading = false;
                if (data.status === 1) {
                    $scope.messages = [];
                    $scope.totalMessages = 0;
                    $scope.totalPages = 1;
                    notify('No messages found.', 'info');
                } else {
                    notify(data.error_message || 'Failed to search messages.', 'error');
                }
            }
        }, function() {
            if (request === messageRequest && currentMessageContext(context)) $scope.loading = false;
        });
    };

    // ── Open/Read Message ────────────────────────────────────
    $scope.openMessage = function(msg) {
        if ($scope.loading || !selectedMessageContext(msg)) return;
        var context = msg._webmailContext;
        var request = ++openRequest;
        var listRequest = messageRequest;
        apiCall('/webmail/api/getMessage', {
            folder: context.folder,
            fromAccount: context.account,
            uid: msg.uid
        }, function(data) {
            if (request !== openRequest || listRequest !== messageRequest || !currentMessageContext(context)) return;
            if (data.status === 1) {
                $scope.openMsg = data.message;
                $scope.openMsg._webmailContext = context;
                // The wmMessageFrame directive shows the message.
                $scope.viewMode = 'read';
                // Only decrement unread count if message was actually unread
                if (!msg.is_read) {
                    msg.is_read = true;
                    $scope.folders.forEach(function(f) {
                        if (f.name === $scope.currentFolder && f.unread_count > 0) {
                            f.unread_count--;
                        }
                    });
                }
            }
        });
    };

    function escapeHtml(value) {
        return String(value || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // The open message as it goes into the editor, which is part of the panel's own page.
    function quotedMessage() {
        return $scope.openMsg.body_html ? wmMessageMarkup.clean($scope.openMsg.body_html)
            : escapeHtml($scope.openMsg.body_text);
    }

    function signatureHtml() {
        return $scope.safeSignatureHtml ? '<br><br><div class="wm-signature">-- <br>' +
            $scope.safeSignatureHtml + '</div>' : '';
    }

    // ── Compose ──────────────────────────────────────────────
    $scope.composeNew = function() {
        $scope.compose = {to: '', cc: '', bcc: '', subject: '', body: '', files: [], inReplyTo: '', references: ''};
        $scope.viewMode = 'compose';
        $scope.showBcc = false;
        $timeout(function() {
            var editor = document.getElementById('wm-compose-body');
            if (editor) {
                editor.innerHTML = signatureHtml();
            }
        }, 100);
        startDraftAutoSave();
    };

    $scope.replyTo = function() {
        if (!$scope.openMsg) return;
        var subj = $scope.openMsg.subject || '';
        $scope.compose = {
            to: $scope.openMsg.from,
            cc: '',
            bcc: '',
            subject: (subj.match(/^Re:/i) ? '' : 'Re: ') + subj,
            body: '',
            files: [],
            inReplyTo: $scope.openMsg.message_id || '',
            references: (($scope.openMsg.references || '') + ' ' + ($scope.openMsg.message_id || '')).trim()
        };
        $scope.viewMode = 'compose';
        $timeout(function() {
            var editor = document.getElementById('wm-compose-body');
            if (editor) {
                var sig = signatureHtml();
                editor.innerHTML = '<br>' + sig + '<br><div class="wm-quoted">On ' + escapeHtml($scope.openMsg.date) + ', ' + escapeHtml($scope.openMsg.from) + ' wrote:<br><blockquote>' + quotedMessage() + '</blockquote></div>';
            }
        }, 100);
        startDraftAutoSave();
    };

    $scope.replyAll = function() {
        if (!$scope.openMsg) return;
        var cc = [];
        if ($scope.openMsg.to) cc.push($scope.openMsg.to);
        if ($scope.openMsg.cc) cc.push($scope.openMsg.cc);
        $scope.compose = {
            to: $scope.openMsg.from,
            cc: cc.join(', '),
            bcc: '',
            subject: (($scope.openMsg.subject || '').match(/^Re:/i) ? '' : 'Re: ') + ($scope.openMsg.subject || ''),
            body: '',
            files: [],
            inReplyTo: $scope.openMsg.message_id || '',
            references: (($scope.openMsg.references || '') + ' ' + ($scope.openMsg.message_id || '')).trim()
        };
        $scope.viewMode = 'compose';
        $timeout(function() {
            var editor = document.getElementById('wm-compose-body');
            if (editor) {
                editor.innerHTML = '<br>' + signatureHtml() + '<br><div class="wm-quoted">On ' + escapeHtml($scope.openMsg.date) + ', ' + escapeHtml($scope.openMsg.from) + ' wrote:<br><blockquote>' + quotedMessage() + '</blockquote></div>';
            }
        }, 100);
        startDraftAutoSave();
    };

    $scope.forwardMsg = function() {
        if (!$scope.openMsg) return;
        var fsubj = $scope.openMsg.subject || '';
        $scope.compose = {
            to: '',
            cc: '',
            bcc: '',
            subject: (fsubj.match(/^Fwd:/i) ? '' : 'Fwd: ') + fsubj,
            body: '',
            files: [],
            inReplyTo: '',
            references: ''
        };
        $scope.viewMode = 'compose';
        $timeout(function() {
            var editor = document.getElementById('wm-compose-body');
            if (editor) {
                editor.innerHTML = '<br>' + signatureHtml() + '<br><div class="wm-forwarded">---------- Forwarded message ----------<br>From: ' + escapeHtml($scope.openMsg.from) + '<br>Date: ' + escapeHtml($scope.openMsg.date) + '<br>Subject: ' + escapeHtml($scope.openMsg.subject) + '<br>To: ' + escapeHtml($scope.openMsg.to) + '<br><br>' + quotedMessage() + '</div>';
            }
        }, 100);
        startDraftAutoSave();
    };

    $scope.updateComposeBody = function() {
        var editor = document.getElementById('wm-compose-body');
        if (editor) {
            $scope.compose.body = editor.innerHTML;
        }
    };

    $scope.execCmd = function(cmd) {
        document.execCommand(cmd, false, null);
    };

    $scope.insertLink = function() {
        var url = prompt('Enter URL:');
        if (url && /^(https?:\/\/|mailto:)/i.test(url.trim())) {
            document.execCommand('createLink', false, url.trim());
        }
    };

    $scope.addFiles = function(files) {
        var selectedFiles = Array.prototype.slice.call(files || []);
        $scope.$evalAsync(function() {
            for (var i = 0; i < selectedFiles.length; i++) {
                $scope.compose.files.push(selectedFiles[i]);
            }
        });
    };

    $scope.removeFile = function(index) {
        $scope.compose.files.splice(index, 1);
    };

    $scope.sendMessage = function() {
        $scope.updateComposeBody();
        $scope.sending = true;
        stopDraftAutoSave();

        var fd = new FormData();
        fd.append('fromAccount', $scope.currentEmail || '');
        fd.append('to', $scope.compose.to);
        fd.append('cc', $scope.compose.cc || '');
        fd.append('bcc', $scope.compose.bcc || '');
        fd.append('subject', $scope.compose.subject);
        fd.append('body', $scope.compose.body);
        fd.append('inReplyTo', $scope.compose.inReplyTo || '');
        fd.append('references', $scope.compose.references || '');
        for (var i = 0; i < $scope.compose.files.length; i++) {
            fd.append('attachment_' + i, $scope.compose.files[i]);
        }

        var sentUnder = signInKeys;
        $http.post('/webmail/api/sendMessage', fd, {
            headers: {
                'X-CSRFToken': getCookie('csrftoken'),
                'Content-Type': undefined
            },
            transformRequest: angular.identity
        }).then(function(resp) {
            $scope.sending = false;
            if (mailboxSignInEnded(resp.data, sentUnder)) return;
            if (resp.data.status === 1) {
                notify('Message sent from ' + (resp.data.sentFrom || 'unknown'));
                $scope.viewMode = 'list';
                $scope.loadMessages();
            } else if (refusedForSignIn(resp.data) && $scope.signInEnded) {
                // The notice above the message says it in words.
            } else {
                notify(resp.data.error_message, 'error');
            }
        }, function() {
            $scope.sending = false;
            notify('Failed to send message.', 'error');
        });
    };

    $scope.saveDraft = function() {
        $scope.updateComposeBody();
        apiCall('/webmail/api/saveDraft', {
            to: $scope.compose.to,
            subject: $scope.compose.subject,
            body: $scope.compose.body
        }, function(data) {
            if (data.status === 1) {
                notify('Draft saved.');
            }
        });
    };

    $scope.discardDraft = function() {
        stopDraftAutoSave();
        $scope.viewMode = 'list';
        $scope.compose = {to: '', cc: '', bcc: '', subject: '', body: '', files: [], inReplyTo: '', references: ''};
    };

    function startDraftAutoSave() {
        stopDraftAutoSave();
        draftTimer = setInterval(function() {
            $scope.updateComposeBody();
            if ($scope.compose.subject || $scope.compose.body || $scope.compose.to) {
                apiCall('/webmail/api/saveDraft', {
                    to: $scope.compose.to,
                    subject: $scope.compose.subject,
                    body: $scope.compose.body
                });
            }
        }, 60000); // Auto-save every 60 seconds
    }

    function stopDraftAutoSave() {
        if (draftTimer) {
            clearInterval(draftTimer);
            draftTimer = null;
        }
    }

    // ── Bulk Actions ─────────────────────────────────────────
    $scope.toggleSelectAll = function() {
        $scope.messages.forEach(function(m) { m.selected = $scope.selectAll; });
    };

    function getSelectedUids() {
        return $scope.messages.filter(function(m) { return m.selected; }).map(function(m) { return m.uid; });
    }

    $scope.bulkDelete = function() {
        if ($scope.deletingMessages || $scope.movingMessages || $scope.loading) return;
        var selected = $scope.messages.filter(function(msg) { return msg.selected; });
        if (selected.length === 0) return;
        if (!selected.every(selectedMessageContext)) {
            notify('The selected folder or account changed. Refresh before deleting.', 'error');
            return;
        }
        var uids = selected.map(function(msg) { return msg.uid; });
        var context = messageContext();
        $scope.deletingMessages = true;
        apiCall('/webmail/api/deleteMessages', {folder: $scope.currentFolder, uids: uids}, function(data) {
            $scope.deletingMessages = false;
            if (data.status === 1) {
                if (!currentMessageContext(context)) return;
                $scope.loadMessages();
                $scope.loadFolders(false);
            } else {
                notify(data.error_message || 'Unable to delete messages. Refresh before retrying.', 'error');
            }
        }, function() {
            $scope.deletingMessages = false;
            notify('Deletion could not be confirmed. Refresh the source folder and Trash before retrying.', 'error');
        });
    };

    $scope.bulkMarkRead = function() {
        var uids = getSelectedUids();
        if (uids.length === 0) return;
        apiCall('/webmail/api/markRead', {folder: $scope.currentFolder, uids: uids}, function() {
            $scope.loadMessages();
            $scope.loadFolders();
        });
    };

    $scope.bulkMarkUnread = function() {
        var uids = getSelectedUids();
        if (uids.length === 0) return;
        apiCall('/webmail/api/markUnread', {folder: $scope.currentFolder, uids: uids}, function() {
            $scope.loadMessages();
            $scope.loadFolders();
        });
    };

    $scope.bulkMove = function(target) {
        if ($scope.deletingMessages || $scope.movingMessages || $scope.loading) return;
        var selected = $scope.messages.filter(function(msg) { return msg.selected; });
        if (selected.length === 0 || !target) return;
        if (!selected.every(selectedMessageContext)) {
            notify('The selected folder or account changed. Refresh before moving.', 'error');
            return;
        }
        var context = messageContext();
        var uids = selected.map(function(msg) { return msg.uid; });
        var destination = target.name || target;
        if (destination === context.folder) {
            notify('Select a different destination folder before moving messages.', 'error');
            return;
        }
        $scope.movingMessages = true;
        apiCall('/webmail/api/moveMessages', {
            folder: context.folder,
            uids: uids,
            targetFolder: destination
        }, function(data) {
            $scope.movingMessages = false;
            if (data.status === 1) {
                if (!currentMessageContext(context)) return;
                $scope.showMoveDropdown = false;
                $scope.moveTarget = '';
                $scope.loadMessages();
                $scope.loadFolders(false);
            } else {
                notify(data.error_message || 'Unable to move messages. Refresh before retrying.', 'error');
            }
        }, function() {
            $scope.movingMessages = false;
            notify('Move could not be confirmed. Refresh the source and destination folders before retrying.', 'error');
        });
    };

    $scope.toggleFlag = function(msg) {
        apiCall('/webmail/api/markFlagged', {folder: $scope.currentFolder, uids: [msg.uid]}, function() {
            msg.is_flagged = !msg.is_flagged;
        });
    };

    $scope.deleteMsg = function(msg) {
        if ($scope.deletingMessages || $scope.movingMessages || $scope.loading) return;
        if (!selectedMessageContext(msg)) {
            notify('The selected folder or account changed. Refresh before deleting.', 'error');
            return;
        }
        var context = msg._webmailContext;
        $scope.deletingMessages = true;
        apiCall('/webmail/api/deleteMessages', {folder: $scope.currentFolder, uids: [msg.uid]}, function(data) {
            $scope.deletingMessages = false;
            if (data.status === 1) {
                if (!currentMessageContext(context)) return;
                if ($scope.openMsg === msg) {
                    $scope.openMsg = null;
                    $scope.viewMode = 'list';
                }
                $scope.loadMessages();
                $scope.loadFolders(false);
            } else {
                notify(data.error_message || 'Unable to delete messages. Refresh before retrying.', 'error');
            }
        }, function() {
            $scope.deletingMessages = false;
            notify('Deletion could not be confirmed. Refresh the source folder and Trash before retrying.', 'error');
        });
    };

    // ── Attachments ──────────────────────────────────────────
    $scope.downloadAttachment = function(att) {
        var form = document.createElement('form');
        form.method = 'POST';
        form.action = '/webmail/api/getAttachment';
        form.target = '_blank';
        var fields = {folder: $scope.currentFolder, uid: $scope.openMsg.uid, partId: att.part_id,
                      fromAccount: $scope.currentEmail || ''};
        fields['csrfmiddlewaretoken'] = getCookie('csrftoken');
        for (var key in fields) {
            var input = document.createElement('input');
            input.type = 'hidden';
            input.name = key;
            input.value = fields[key];
            form.appendChild(input);
        }
        document.body.appendChild(form);
        form.submit();
        document.body.removeChild(form);
    };

    // ── View Mode ────────────────────────────────────────────
    $scope.setView = function(mode) {
        stopDraftAutoSave();
        $scope.viewMode = mode;
        $scope.openMsg = null;
        resetPasswordForm();
        if (mode === 'contacts') $scope.loadContacts();
        if (mode === 'rules') $scope.loadRules();
        if (mode === 'settings') $scope.loadSettings();
    };

    // ── Contacts ─────────────────────────────────────────────
    $scope.loadContacts = function() {
        apiCall('/webmail/api/listContacts', {}, function(data) {
            if (data.status === 1) {
                $scope.contacts = data.contacts;
                $scope.filteredContacts = data.contacts;
            }
        });
    };

    $scope.filterContacts = function() {
        var q = ($scope.contactSearch || '').toLowerCase();
        $scope.filteredContacts = $scope.contacts.filter(function(c) {
            return (c.display_name || '').toLowerCase().indexOf(q) >= 0 ||
                   (c.email_address || '').toLowerCase().indexOf(q) >= 0;
        });
    };

    $scope.newContact = function() {
        $scope.editingContact = {display_name: '', email_address: '', phone: '', organization: '', notes: ''};
    };

    $scope.editContact = function(c) {
        $scope.editingContact = angular.copy(c);
    };

    $scope.saveContact = function() {
        var c = $scope.editingContact;
        var url = c.id ? '/webmail/api/updateContact' : '/webmail/api/createContact';
        apiCall(url, {
            id: c.id,
            displayName: c.display_name,
            emailAddress: c.email_address,
            phone: c.phone,
            organization: c.organization,
            notes: c.notes
        }, function(data) {
            if (data.status === 1) {
                $scope.editingContact = null;
                $scope.loadContacts();
                notify('Contact saved.');
            } else {
                notify(data.error_message, 'error');
            }
        });
    };

    $scope.removeContact = function(c) {
        if (!confirm('Delete contact ' + (c.display_name || c.email_address) + '?')) return;
        apiCall('/webmail/api/deleteContact', {id: c.id}, function(data) {
            if (data.status === 1) {
                $scope.loadContacts();
            }
        });
    };

    $scope.composeToContact = function(c) {
        $scope.compose = {to: c.email_address, cc: '', bcc: '', subject: '', body: '', files: [], inReplyTo: '', references: ''};
        $scope.viewMode = 'compose';
        $scope.showBcc = false;
        $timeout(function() {
            var editor = document.getElementById('wm-compose-body');
            if (editor) {
                editor.innerHTML = signatureHtml();
            }
        }, 100);
        startDraftAutoSave();
    };

    // ── Sieve Rules ──────────────────────────────────────────
    $scope.loadRules = function() {
        apiCall('/webmail/api/listRules', {}, function(data) {
            if (data.status === 1) {
                $scope.sieveRules = data.rules;
            }
        });
    };

    $scope.newRule = function() {
        $scope.editingRule = {
            name: '', priority: 0, conditionField: 'from',
            conditionType: 'contains', conditionValue: '',
            actionType: 'move', actionValue: ''
        };
    };

    $scope.editRule = function(rule) {
        $scope.editingRule = {
            id: rule.id,
            name: rule.name,
            priority: rule.priority,
            conditionField: rule.condition_field,
            conditionType: rule.condition_type,
            conditionValue: rule.condition_value,
            actionType: rule.action_type,
            actionValue: rule.action_value
        };
    };

    $scope.saveRule = function() {
        var r = $scope.editingRule;
        var url = r.id ? '/webmail/api/updateRule' : '/webmail/api/createRule';
        apiCall(url, r, function(data) {
            if (data.status === 1) {
                $scope.editingRule = null;
                $scope.loadRules();
                if (data.otherActiveScript) {
                    // Only one filter script can be active per mailbox.
                    if (confirm('Rule saved. The filter script "' + data.otherActiveScript +
                                '" set up in another mail client is active on this mailbox, so ' +
                                'these rules are not applied. Replace it with the rules from this page?')) {
                        apiCall('/webmail/api/activateRules', {}, function(result) {
                            notify(result.status === 1 ? 'Rules activated.' : result.error_message,
                                   result.status === 1 ? undefined : 'error');
                        });
                    } else {
                        notify('Rule saved. The other filter script stays active.');
                    }
                } else {
                    notify('Rule saved.');
                }
            } else {
                notify(data.error_message, 'error');
            }
        });
    };

    $scope.removeRule = function(rule) {
        if (!confirm('Delete rule "' + rule.name + '"?')) return;
        apiCall('/webmail/api/deleteRule', {id: rule.id}, function(data) {
            if (data.status === 1) {
                $scope.loadRules();
            }
        });
    };

    // ── Settings ─────────────────────────────────────────────
    $scope.loadSettings = function() {
        var account = $scope.currentEmail;
        apiCall('/webmail/api/getSettings', {}, function(data) {
            if (account !== $scope.currentEmail) return;
            if (data.status === 1) {
                $scope.wmSettings = data.settings;
                $scope.safeSignatureHtml = data.settings.signatureHtml || '';
                if ($scope.wmSettings.messagesPerPage) {
                    $scope.perPage = parseInt($scope.wmSettings.messagesPerPage);
                }
            }
        });
    };

    $scope.saveSettings = function() {
        var account = $scope.currentEmail;
        apiCall('/webmail/api/saveSettings', angular.copy($scope.wmSettings), function(data) {
            if (account !== $scope.currentEmail) return;
            if (data.status === 1) {
                $scope.wmSettings.signatureHtml = data.signatureHtml || '';
                $scope.safeSignatureHtml = data.signatureHtml || '';
                notify('Settings saved.');
                if ($scope.wmSettings.messagesPerPage) {
                    $scope.perPage = parseInt($scope.wmSettings.messagesPerPage);
                }
            } else {
                notify(data.error_message, 'error');
            }
        });
    };

    // ── Password ─────────────────────────────────────────────
    // The mailbox user's own password.  The server takes the mailbox from the
    // session; the name sent along only says which mailbox this page shows, so
    // that a page left open from another sign-in changes nothing.  The outcome
    // is a code and the page shows its own (translated) sentence for it.
    function resetPasswordForm() {
        $scope.passwordForm = {current: '', next: '', confirm: ''};
        $scope.passwordResult = '';
        $scope.passwordBusy = false;
    }
    resetPasswordForm();

    $scope.changePassword = function() {
        var form = $scope.passwordForm;
        if ($scope.passwordBusy) return;
        if (!form.current || !form.next || !form.confirm) {
            $scope.passwordResult = 'missing';
            return;
        }
        if (form.next !== form.confirm) {
            $scope.passwordResult = 'mismatch';
            return;
        }
        $scope.passwordBusy = true;
        $scope.passwordResult = '';
        $http.post('/webmail/api/changePassword', {
            fromAccount: $scope.currentEmail || '',
            currentPassword: form.current,
            newPassword: form.next,
            confirmPassword: form.confirm
        }, {headers: {'X-CSRFToken': getCookie('csrftoken')}}).then(function(resp) {
            var code = resp.data && resp.data.code;
            signInKeys += 1;
            resetPasswordForm();
            // An answer without a code comes from the session check, not from
            // the password change: this sign-in has ended.
            $scope.passwordResult = code || 'signin';
        }, function(err) {
            // The answer was lost; the password may have been changed all the same.
            signInKeys += 1;
            resetPasswordForm();
            $scope.passwordResult = err && err.status === 403 ? 'reload' : 'failed';
        });
    };

}]);
