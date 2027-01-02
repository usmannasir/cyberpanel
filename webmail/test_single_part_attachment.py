"""A message whose only part is a file is offered as a download, not shown as text (DMARC reports are sent so)."""
import base64
import unittest
from unittest import mock

from webmail.services.email_parser import EmailParser
from webmail.services.imap_client import IMAPClient

ZIP = b'PK\x03\x04' + bytes(range(256)) * 4


def message(content_type, body, disposition=None, encoding=None):
    lines = [b'Subject: Report domain: example.test', b'From: reports@example.org', b'MIME-Version: 1.0',
             b'Content-Type: ' + content_type]
    if disposition:
        lines.append(b'Content-Disposition: ' + disposition)
    if encoding:
        lines.append(b'Content-Transfer-Encoding: ' + encoding)
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


ZIP_MAIL = message(b'application/zip; name="report.zip"', base64.encodebytes(ZIP),
                   b'attachment; filename="report.zip"', b'base64')
ZIP_BARE = message(b'application/zip', base64.encodebytes(ZIP), None, b'base64')
MULTI = (b'Subject: two parts\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b"\r\n\r\n'
         b'--b\r\nContent-Type: text/plain\r\n\r\nhello\r\n'
         b'--b\r\nContent-Type: application/zip\r\nContent-Disposition: attachment; filename="a.zip"\r\n'
         b'Content-Transfer-Encoding: base64\r\n\r\n' + base64.encodebytes(ZIP) + b'--b--\r\n')


def download(raw, part_id):
    client = object.__new__(IMAPClient)
    client.conn = mock.Mock()
    client.conn.uid.return_value = ('OK', [(b'7 (RFC822 {%d}' % len(raw), raw), b')'])
    with mock.patch.object(IMAPClient, '_select'), mock.patch.object(IMAPClient, '_uid_set', return_value='7'):
        return client.get_attachment('INBOX', '7', part_id)


class SinglePartTests(unittest.TestCase):
    def test_a_message_that_is_only_a_zip_is_one_attachment_and_no_text(self):
        for raw, name in ((ZIP_MAIL, 'report.zip'), (ZIP_BARE, 'attachment_0')):
            parsed = EmailParser.parse_message(raw)
            self.assertEqual('', parsed['body_text'])
            self.assertEqual('', parsed['body_html'])
            self.assertTrue(parsed['has_attachments'])
            self.assertEqual([{'part_id': 0, 'filename': name, 'content_type': 'application/zip', 'size': len(ZIP)}],
                             parsed['attachments'])

    def test_its_download_gives_the_file_back_unchanged(self):
        self.assertEqual(('report.zip', 'application/zip', ZIP), download(ZIP_MAIL, 0))
        self.assertEqual(('report.zip', 'application/zip', ZIP), download(ZIP_MAIL, '0'))
        self.assertEqual(('attachment', 'application/zip', ZIP), download(ZIP_BARE, 0))
        self.assertIsNone(download(ZIP_MAIL, 1))

    def test_a_text_file_sent_as_attachment_is_a_download_too(self):
        raw = message(b'text/csv; charset="utf-8"', b'a,b\r\n1,2\r\n', b'attachment; filename="rows.csv"')
        parsed = EmailParser.parse_message(raw)
        self.assertEqual('', parsed['body_text'])
        self.assertEqual('rows.csv', parsed['attachments'][0]['filename'])
        self.assertEqual(b'a,b\r\n1,2\r\n', download(raw, 0)[2])

    def test_ordinary_text_and_html_messages_are_shown_as_before(self):
        parsed = EmailParser.parse_message(message(b'text/plain; charset="utf-8"', b'hello there\r\n'))
        self.assertEqual('hello there\r\n', parsed['body_text'])
        self.assertEqual([], parsed['attachments'])
        parsed = EmailParser.parse_message(message(b'text/html; charset="utf-8"', b'<p>hello</p>'))
        self.assertIn('<p>hello</p>', parsed['body_html'])
        self.assertFalse(parsed['has_attachments'])
        self.assertIsNone(download(message(b'text/plain', b'hello'), 0))

    def test_messages_of_several_parts_are_numbered_as_before(self):
        parsed = EmailParser.parse_message(MULTI)
        self.assertEqual('hello', parsed['body_text'].strip())
        self.assertEqual([(0, 'a.zip')], [(a['part_id'], a['filename']) for a in parsed['attachments']])
        self.assertEqual(('a.zip', 'application/zip', ZIP), download(MULTI, 0))
        self.assertIsNone(download(MULTI, 1))


if __name__ == '__main__':
    unittest.main()
