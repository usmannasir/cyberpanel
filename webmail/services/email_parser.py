import email
import base64
import re
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, NavigableString

from .mime_utils import decode_mime_bytes, decode_mime_header


class EmailParser:
    """Parse MIME messages and sanitize HTML content."""

    SAFE_TAGS = {
        'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code',
        'col', 'colgroup', 'dd', 'del', 'details', 'div', 'dl', 'dt', 'em',
        'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr',
        'i', 'img', 'ins', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's',
        'small', 'span', 'strong', 'sub', 'summary', 'sup', 'table',
        'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul', 'wbr',
        'font', 'center', 'big',
    }

    SAFE_ATTRS = {
        'href', 'src', 'alt', 'title', 'width', 'height',
        'colspan', 'rowspan', 'cellpadding', 'cellspacing',
        'border', 'align', 'valign', 'bgcolor', 'color', 'size', 'face',
        'dir', 'lang', 'start', 'type', 'target', 'rel',
    }

    SAFE_HREF_SCHEMES = {'http', 'https', 'mailto'}
    SAFE_SRC_SCHEMES = {'cid'}

    @staticmethod
    def _decode_header_value(value):
        return decode_mime_header(value)

    @classmethod
    def parse_message(cls, raw_bytes):
        """Parse raw email bytes into a structured dict."""
        if isinstance(raw_bytes, str):
            raw_bytes = raw_bytes.encode('utf-8')
        msg = email.message_from_bytes(raw_bytes)

        subject = cls._decode_header_value(msg.get('Subject', ''))
        from_addr = cls._decode_header_value(msg.get('From', ''))
        to_addr = cls._decode_header_value(msg.get('To', ''))
        cc_addr = cls._decode_header_value(msg.get('Cc', ''))
        date_str = msg.get('Date', '')
        message_id = msg.get('Message-ID', '')
        in_reply_to = msg.get('In-Reply-To', '')
        references = msg.get('References', '')

        date_iso = ''
        try:
            dt = parsedate_to_datetime(date_str)
            date_iso = dt.isoformat()
        except Exception:
            date_iso = date_str

        body_html = ''
        body_text = ''
        attachments = []
        part_idx = 0

        if msg.is_multipart():
            for part in msg.walk():
                content_type = part.get_content_type()
                disposition = str(part.get('Content-Disposition', ''))

                if content_type == 'multipart':
                    continue

                if 'attachment' in disposition or (content_type not in ('text/html', 'text/plain') and disposition):
                    filename = part.get_filename()
                    if filename:
                        filename = cls._decode_header_value(filename)
                    else:
                        filename = 'attachment_%d' % part_idx
                    attachments.append({
                        'part_id': part_idx,
                        'filename': filename,
                        'content_type': content_type,
                        'size': len(part.get_payload(decode=True) or b''),
                    })
                    part_idx += 1
                elif content_type == 'text/html':
                    payload = part.get_payload(decode=True)
                    body_html = decode_mime_bytes(
                        payload, part.get_content_charset())
                elif content_type == 'text/plain':
                    payload = part.get_payload(decode=True)
                    body_text = decode_mime_bytes(
                        payload, part.get_content_charset())
        else:
            content_type = msg.get_content_type()
            disposition = str(msg.get('Content-Disposition', ''))
            payload = msg.get_payload(decode=True)
            if cls.single_part_is_attachment(content_type, disposition):
                # A message that is nothing but a file (a report sent as a bare
                # ZIP, for example): offered as a download, not shown as text.
                filename = msg.get_filename()
                attachments.append({
                    'part_id': 0,
                    'filename': cls._decode_header_value(filename) if filename else 'attachment_0',
                    'content_type': content_type,
                    'size': len(payload or b''),
                })
            elif payload:
                decoded = decode_mime_bytes(payload, msg.get_content_charset())
                if content_type == 'text/html':
                    body_html = decoded
                else:
                    body_text = decoded

        if body_html:
            body_html = cls.sanitize_html(body_html)

        preview = cls.extract_preview(body_text or body_html, 200)

        return {
            'subject': subject,
            'from': from_addr,
            'to': to_addr,
            'cc': cc_addr,
            'date': date_str,
            'date_iso': date_iso,
            'message_id': message_id,
            'in_reply_to': in_reply_to,
            'references': references,
            'body_html': body_html,
            'body_text': body_text,
            'attachments': attachments,
            'preview': preview,
            'has_attachments': len(attachments) > 0,
        }

    @staticmethod
    def single_part_is_attachment(content_type, disposition):
        """Whether a message that has one part only is a file to download rather than a text to show."""
        return 'attachment' in disposition or not content_type.startswith('text/')

    @classmethod
    def sanitize_html(cls, html):
        """Parse and sanitize an HTML email with a conservative allowlist."""
        if not html:
            return ''

        soup = BeautifulSoup(str(html), 'html.parser')
        # Only elements and plain text stay. Every other kind of node (comments,
        # declarations, instructions, marked sections and whatever a later parser
        # adds) is its own subclass of the text class and is written out unescaped.
        for node in list(soup.descendants):
            if isinstance(node, NavigableString) and type(node) is not NavigableString:
                node.extract()

        for tag in list(soup.find_all(True)):
            name = str(tag.name or '').lower()
            if name in ('html', 'body'):
                tag.unwrap()
                continue
            if name not in cls.SAFE_TAGS:
                tag.decompose()
                continue

            sanitized_attributes = {}
            for raw_name, raw_value in list(tag.attrs.items()):
                attribute = str(raw_name).lower()
                if attribute not in cls.SAFE_ATTRS:
                    continue
                if isinstance(raw_value, (list, tuple)):
                    value = ' '.join(str(item) for item in raw_value)
                else:
                    value = str(raw_value)

                if attribute == 'href':
                    value = cls._sanitize_link(value)
                elif attribute == 'src':
                    value = cls._sanitize_image_source(value)
                elif attribute == 'target':
                    value = '_blank' if value.lower() == '_blank' else '_self'
                sanitized_attributes[attribute] = value

            if name == 'a' and sanitized_attributes.get('target') == '_blank':
                sanitized_attributes['rel'] = 'noopener noreferrer'
            tag.attrs = sanitized_attributes

        return str(soup)

    @staticmethod
    def _sanitize_url(value, allowed_schemes):
        value = ''.join(character for character in value.strip() if ord(character) >= 0x20)
        try:
            scheme = urlsplit(value).scheme.lower()
        except ValueError:
            return ''
        return value if scheme in allowed_schemes else ''

    @classmethod
    def _sanitize_link(cls, value):
        # A relative link in a message would point into the panel itself
        # (the page showing it); only in-message anchors stay relative.
        # Browsers also read "https:/path" and "https:path" on an https page
        # as relative, so a web link must name its host after "//".
        value = ''.join(character for character in value.strip() if ord(character) >= 0x20)
        if value.startswith('#'):
            return value
        if '\\' in value:
            return ''
        if value.startswith('//'):
            value = 'https:' + value
        value = cls._sanitize_url(value, cls.SAFE_HREF_SCHEMES)
        scheme, separator, rest = value.partition(':')
        if scheme.lower() in ('http', 'https'):
            try:
                host = urlsplit(value).hostname
            except ValueError:
                return ''
            if not rest.startswith('//') or not host:
                return ''
        return value

    @classmethod
    def _sanitize_image_source(cls, value):
        value = ''.join(character for character in value.strip() if ord(character) >= 0x20)
        if value.startswith('//'):
            value = 'https:' + value
        try:
            scheme = urlsplit(value).scheme.lower()
        except ValueError:
            return ''
        if scheme in ('http', 'https'):
            encoded_url = base64.urlsafe_b64encode(value.encode('utf-8')).decode('ascii')
            return '/webmail/api/proxyImage?url=%s' % encoded_url
        return value if scheme in cls.SAFE_SRC_SCHEMES else ''

    @staticmethod
    def extract_preview(text, max_length=200):
        """Extract a short text preview from email body."""
        if not text:
            return ''
        # Strip HTML tags if present
        clean = re.sub(r'<[^>]+>', ' ', text)
        # Collapse whitespace
        clean = re.sub(r'\s+', ' ', clean).strip()
        if len(clean) > max_length:
            return clean[:max_length] + '...'
        return clean
