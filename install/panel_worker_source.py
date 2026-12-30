"""Prepare the source the panel's web worker (lswsgi) is built from.

    python panel_worker_source.py DIRECTORY

unpacks the source into DIRECTORY/wsgi-lsapi-2.1, ready for ./configure.py and
make. The exit status is 1, and nothing may be built, when anything about the
source is not as expected.

The archive is LiteSpeed's wsgi-lsapi 2.1, unchanged, and part of the panel:
no build downloads it, and its checksum is compared before it is opened. Two
changes are made to the unpacked source:

* install/lswsgi_idle_lock.py lets Python threads run while the worker waits
  for a request;
* the worker reads every request's body to its end before it takes the next
  request (below).

lscpd keeps its connection to a worker for one request after another. The
library ends a response without taking what is left of that request's body,
and those bytes are then read as the beginning of the next request.
CyberCP/requestBodyDrain.py takes them once the application has answered, but
the worker answers some requests itself, without calling the application. The
end of every request is in the library, so the body is taken there. A
connection whose request has no known end, or was not read to it, is closed
and not used again.
"""
import hashlib
import io
import os
import shutil
import sys
import tarfile
from pathlib import PurePosixPath

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # python -I leaves the script's own directory out
import lswsgi_idle_lock  # noqa: E402

DIRECTORY = 'wsgi-lsapi-2.1'
ARCHIVE = os.path.join(HERE, DIRECTORY + '.tgz')
SHA256 = '7ae498cea2989e56be0c298fd9ed9edeed6a2afbc4cdadb04f28c252da2f0cb9'
SOURCE_LIMIT = 16 * 1024 * 1024

# Shown by "lswsgi -v": tells a worker with these changes from one without.
VERSION = ('#define LSAPI_WSGI_VERSION      "2.1.0"\n',
           '#define LSAPI_WSGI_VERSION      "2.1.0-cyberpanel1"\n')

FINISH = 'int LSAPI_Finish_r( LSAPI_Request * pReq )\n{\n'
FINISH_END = '\n}\n'
TAKE_BODY = '''/* Take what is left of the request's body from the connection. 1 when the
   connection then stands at the end of this request, so that it can be used
   for the next one. */
static int lsapi_take_req_body( LSAPI_Request * pReq )
{
    char    rest[16384];
    ssize_t len;

    if ( pReq->m_reqBodyLen < 0 )
        return 0;
    while ( ( len = LSAPI_ReadReqBody_r( pReq, rest, sizeof( rest ) ) ) > 0 )
        ;
    return len == 0 && pReq->m_reqBodyRead == pReq->m_reqBodyLen
           && pReq->m_bufRead == pReq->m_bufProcessed;
}


'''
FINISH_EDITS = (
    ('        if ( pReq->m_fd != -1 )\n        {\n',
     '        if ( pReq->m_fd != -1 )\n        {\n'
     '            int reusable = lsapi_take_req_body( pReq );\n'
     '            int endLen = reusable ? LSAPI_PACKET_HEADER_LEN\n'
     '                                  : LSAPI_PACKET_HEADER_LEN << 1;\n\n'),
    ('            pReq->m_pIovecCur->iov_len  = LSAPI_PACKET_HEADER_LEN;\n'
     '            pReq->m_totalLen += LSAPI_PACKET_HEADER_LEN;\n',
     '            pReq->m_pIovecCur->iov_len  = endLen;\n'
     '            pReq->m_totalLen += endLen;\n'),
    ('            LSAPI_Flush_r( pReq );\n',
     '            LSAPI_Flush_r( pReq );\n'
     '            if ( !reusable )\n'
     '                lsapi_close_connection( pReq );\n'),
)

END = '        LSAPI_Finish();\n'
WAIT_HELPER = 'static int wsgi_wait_for_request(int holds_lock)\n'
WAIT_CALL = '    while ( wsgi_wait_for_request( %s ) >= 0 )\n'
END_HELPER = '''/* Ending a request can wait for the rest of its body, so other threads may run. */
static void wsgi_end_request(int holds_lock)
{
    PyThreadState *waiting = NULL;

    if (holds_lock)
        waiting = PyEval_SaveThread();
    LSAPI_Finish_r(&g_req);
    if (holds_lock)
        PyEval_RestoreThread(waiting);
}


'''


def replaced(text, old, new):
    if text.count(old) != 1:
        raise ValueError('unexpected lswsgi source')
    return text.replace(old, new)


def library_with_whole_requests(source):
    """lsapilib.c with every request's body read before the request ends."""
    if source.count(FINISH) != 1:
        raise ValueError('unexpected lswsgi source')
    start = source.index(FINISH)
    end = source.index(FINISH_END, start) + len(FINISH_END)
    finish = source[start:end]
    for old, new in FINISH_EDITS:
        finish = replaced(finish, old, new)
    return source[:start] + TAKE_BODY + finish + source[end:]


def main_with_whole_requests(source):
    """main.c with both changes and its own version."""
    source = lswsgi_idle_lock.patched(replaced(source, *VERSION))
    for condition in ('app != NULL', 'gil_held'):
        if WAIT_CALL % condition in source:
            break
    else:
        raise ValueError('unexpected lswsgi source')
    source = replaced(source, END, '        wsgi_end_request( %s );\n' % condition)
    return replaced(source, lswsgi_idle_lock.MAIN, END_HELPER + lswsgi_idle_lock.MAIN)


def read_archive(path=ARCHIVE):
    with open(path, 'rb') as handle:
        archive = handle.read()
    if hashlib.sha256(archive).hexdigest() != SHA256:
        raise ValueError('the worker source archive is not the one this release ships')
    return archive


def unpack(archive, directory, limit=SOURCE_LIMIT):
    """Write the archive's plain files below `directory`; anything else is refused."""
    written = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as source:
        for member in source:
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or path.parts[:1] != (DIRECTORY,):
                raise ValueError('unexpected path in the worker source: ' + member.name)
            target = os.path.join(directory, *path.parts)
            if member.isdir():
                os.makedirs(target, exist_ok=True)
            elif member.isreg():
                written += member.size
                if written > limit:
                    raise ValueError('the worker source is larger than expected')
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, 'wb') as output:
                    shutil.copyfileobj(source.extractfile(member), output)
            else:
                raise ValueError('unexpected entry in the worker source: ' + member.name)


def prepare(directory, archive=ARCHIVE):
    """The path of the source, checked, unpacked below `directory` and changed."""
    unpack(read_archive(archive), directory)
    source = os.path.join(directory, DIRECTORY)
    for name, change in (('lsapilib.c', library_with_whole_requests), ('main.c', main_with_whole_requests)):
        path = os.path.join(source, name)
        with open(path, encoding='utf-8') as handle:
            text = change(handle.read())
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)
    return source


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: panel_worker_source.py DIRECTORY')
    try:
        prepare(sys.argv[1])
    except (OSError, ValueError, EOFError, tarfile.TarError) as error:
        sys.exit('The panel web worker source was not prepared: %s' % error)
