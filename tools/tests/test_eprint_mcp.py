import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

spec = importlib.util.spec_from_file_location('eprint_mcp', Path(__file__).resolve().parents[1] / 'eprint_mcp.py')
ep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ep)


def oai_record(pid, title, authors, abstract, category='Foundations', submitted='2024-01-01T00:00:00Z',
               updated=None, deleted=False):
    updated = updated or submitted
    status = ' status="deleted"' if deleted else ''
    creators = ''.join('<dc:creator>%s</dc:creator>' % a for a in authors)
    return ('<record><header%s><identifier>oai:eprint.iacr.org:%s</identifier><datestamp>%s</datestamp></header>'
            '<metadata><oai_dc:dc xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier>https://eprint.iacr.org/%s</dc:identifier>'
            '<dc:title>%s</dc:title>%s<dc:subject>%s</dc:subject><dc:description>%s</dc:description>'
            '<dc:date>%s</dc:date><dc:date>%s</dc:date><dc:rights>https://creativecommons.org/licenses/by/4.0/</dc:rights>'
            '</oai_dc:dc></metadata></record>' % (status, pid, updated, pid, title, creators, category, abstract,
                                                   submitted, updated))


def oai_page(records, token=None, size=None):
    tok = ''
    if token is not None:
        tok = '<resumptionToken expirationDate="2999-01-01T00:00:00Z" completeListSize="%s">%s</resumptionToken>' % (
            size or '', token)
    return ('<?xml version="1.0"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>%s%s'
            '</ListRecords></OAI-PMH>' % (''.join(records), tok)).encode()


def oai_error(code):
    return ('<?xml version="1.0"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
            '<error code="%s">problem</error></OAI-PMH>' % code).encode()


PAGE1 = [
    oai_record('2026/100', 'Zero-Knowledge Proofs for Lattice Signatures', ['Ivar Lindgård', 'Mara Zandt'],
               'We build zero-knowledge proofs for lattice-based signatures.', 'Public-key cryptography',
               '2026-03-01T00:00:00Z', '2026-05-02T10:00:00Z'),
    oai_record('2025/111', 'Garbled Lookup Gates', ['Wei Liu', 'Ana Costa'],
               'Garbled circuits extended with lookup tables from homomorphic secret sharing.',
               'Cryptographic protocols', '2025-02-17T10:37:41Z', '2025-06-09T11:35:32Z'),
]
PAGE2 = [
    oai_record('2022/678', 'New Constructions of Collapsing Hashes', ['Mara Zandt'],
               'Collapsing is a post-quantum strengthening of collision resistance.', 'Foundations',
               '2022-05-30T00:00:00Z', '2022-05-31T00:00:00Z'),
    oai_record('2010/001', 'Private Information Retrieval Lower Bounds', ['Yael Ivri', 'Lin Li'],
               'Lower bounds for PIR protocols.', 'Foundations', '2010-01-01T00:00:00Z'),
]


class FakeOAI:
    """Serves a two-page harvest, then whatever `incremental` holds for from= requests."""

    def __init__(self, fail_on=None):
        self.urls = []
        self.fail_on = fail_on
        self.incremental = oai_error('noRecordsMatch')

    def __call__(self, url, tries=3):
        self.urls.append(url)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if self.fail_on and self.fail_on in url:
            raise ep.ToolError('network error')
        if 'from' in q:
            return 200, {}, self.incremental
        if q.get('resumptionToken') == ['tok2']:
            return 200, {}, oai_page(PAGE2)
        if q.get('resumptionToken'):
            return 200, {}, oai_error('badResumptionToken')
        return 200, {}, oai_page(PAGE1, 'tok2', 4)


PAPER_HTML = '''<html><body><nav><h3>Menu</h3></nav><main id="eprintContent">
<h4>Paper 2022/678</h4><h3 class="mb-3"><a href="/2022/678.pdf">New Constructions of Collapsing Hashes</a></h3>
<div class="author"><span class="authorName">Mara Zandt</span><a href="https://orcid.org/0000-0000-0000-0000"><img></a><span class="affiliation">, Example Labs</span><span class="affiliation">, Example University</span></div>
<h5 class="mt-3">Abstract</h5><p style="white-space: pre-wrap;">Collapsing is a &#34;post-quantum&#34; notion.

Second paragraph.</p>
<div id="metadata"><dl><dt>Available format(s)</dt><dd><a href="/2022/678.pdf"><img>PDF</a></dd>
<dt>Category</dt><dd><a href="/search?category=FOUNDATIONS"><small>Foundations</small></a></dd>
<dt>Publication info</dt><dd>Published by the IACR in CRYPTO 2030</dd>
<dt>Keywords</dt><dd class="keywords"><a href="#" class="me-2 badge keyword">hash function</a><a href="#" class="me-2 badge keyword">  quantum</a></dd>
<dt>Contact author(s)</dt><dd>someone at example com</dd>
<dt>History</dt><dd>2022-05-31: approved</dd><dd>2022-05-30: received</dd><dd><a href="/archive/versions/2022/678">See all versions</a></dd>
<dt>License</dt><dd><a rel="license" href="https://creativecommons.org/licenses/by/4.0/"><img><br><small>CC BY</small></a></dd>
</dl></div><pre id="bibtex">
@misc{cryptoeprint:2022/678,
      title = {New Constructions of Collapsing Hashes}
}
</pre></main></body></html>'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in [('STATE_DIR', self.tmp.name), ('OAI_PAUSE', 0), ('BUILD_WAIT', 0)]:
            p = patch.object(ep, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(ep, 'start_background_sync', lambda: None)
        p.start()
        self.addCleanup(p.stop)

    def harvest(self, fake=None):
        fake = fake or FakeOAI()
        with patch.object(ep, 'http_get', fake):
            result = ep.sync()
        return fake, result


class ParsingTests(unittest.TestCase):
    def test_paper_ids(self):
        for s in ['2022/678', 'https://eprint.iacr.org/2022/678.pdf', 'ia.cr/2022/678', 'cryptoeprint:2022/678',
                  '2022/0678', 'oai:eprint.iacr.org:2022/678']:
            self.assertEqual(ep.paper_id(s), '2022/678', s)
        self.assertEqual(ep.paper_id('1996/1'), '1996/001')
        self.assertEqual(ep.paper_id('https://eprint.iacr.org/2026/3162'), '2026/3162')
        with self.assertRaises(ep.ToolError):
            ep.paper_id('arxiv 2401.12345')

    def test_fts_query_quotes_punctuated_words(self):
        self.assertEqual(ep.fts_query('zero-knowledge proofs'), ('"zero-knowledge" proofs', ['"zero-knowledge"', 'proofs'], False))
        self.assertEqual(ep.fts_query("O'Neill")[0], '"O\'Neill"')
        match, plain, ops = ep.fts_query('title: "garbled circuits" OR authors:Ivri obfuscat* -')
        self.assertEqual(match, 'title:"garbled circuits" OR authors:Ivri obfuscat*')
        self.assertTrue(ops)
        self.assertEqual(plain, [])

    def test_author_match(self):
        folded = ep.fold('Ivar Lindgård; Wei Liu; Mara Zandt; Søren Eller')
        self.assertTrue(ep.author_match(folded, 'Lindgard'))
        self.assertTrue(ep.author_match(folded, 'M. Zandt'))
        self.assertTrue(ep.author_match(folded, 'soren'))
        self.assertFalse(ep.author_match(folded, 'Li'))
        self.assertFalse(ep.author_match(folded, 'Mark Liu'))

    def test_paper_page(self):
        p = ep.parse_paper_page(PAPER_HTML)
        self.assertEqual(p['title'], 'New Constructions of Collapsing Hashes')
        self.assertEqual(p['authors'], [{'name': 'Mara Zandt', 'affiliations': ['Example Labs', 'Example University'],
                                         'orcid': '0000-0000-0000-0000'}])
        self.assertEqual(p['abstract'], 'Collapsing is a "post-quantum" notion.\n\nSecond paragraph.')
        self.assertEqual(p['category'], 'Foundations')
        self.assertEqual(p['publication'], 'Published by the IACR in CRYPTO 2030')
        self.assertEqual(p['keywords'], ['hash function', 'quantum'])
        self.assertEqual(p['history'], ['2022-05-31: approved', '2022-05-30: received'])
        self.assertEqual(p['license'], 'CC BY (https://creativecommons.org/licenses/by/4.0/)')
        self.assertEqual(p['formats'], ['PDF'])
        self.assertTrue(p['bibtex'].startswith('@misc{cryptoeprint:2022/678'))
        self.assertFalse(p['withdrawn'])
        text = ep.fmt_paper('2022/678', p)
        self.assertIn('Authors: Mara Zandt (Example Labs; Example University) ORCID 0000-0000-0000-0000', text)
        self.assertNotIn('example com', text)
        withdrawn = ep.parse_paper_page(PAPER_HTML.replace('<dd>2022-05-31: approved</dd>', '<dd>2023-01-02: withdrawn</dd>'))
        self.assertTrue(withdrawn['withdrawn'])
        self.assertIn('[WITHDRAWN]', ep.fmt_paper('2022/678', withdrawn))

    def test_pages_and_span(self):
        self.assertEqual(ep.parse_pages('1-3,7,9-', 10), [1, 2, 3, 7, 9, 10])
        self.assertEqual(ep.parse_pages(None, 3), [1, 2, 3])
        self.assertEqual(ep.span([1, 2, 3, 7, 9, 10]), '1-3,7,9-10')
        with self.assertRaises(ep.ToolError):
            ep.parse_pages('20-30', 10)
        with self.assertRaises(ep.ToolError):
            ep.parse_pages('intro', 10)


class SyncTests(Base):
    def test_full_then_fresh_then_incremental(self):
        fake, result = self.harvest()
        self.assertIn('harvested 4 records (0 withdrawn) in 2 pages', result)
        con = ep.db()
        meta = ep.get_meta(con)
        self.assertEqual(meta['complete'], '1')
        self.assertEqual(meta['max_datestamp'], '2026-05-02T10:00:00Z')
        self.assertEqual(con.execute('SELECT authors FROM papers WHERE id = ?', ('2026/100',)).fetchone()[0],
                         'Ivar Lindgård; Mara Zandt')
        with patch.object(ep, 'http_get', fake):
            self.assertIn('fresh', ep.sync())
            fake.incremental = oai_page([oai_record('2022/678', 'Collapsing Hashes v2', ['Mara Zandt'], 'New text.',
                                                    submitted='2022-05-30T00:00:00Z', updated='2026-06-01T00:00:00Z'),
                                         oai_record('2010/001', '', [], '', updated='2026-06-02T00:00:00Z', deleted=True)])
            self.assertIn('updated 2 records (1 withdrawn) in 1 pages', ep.sync(force=True))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(fake.urls[-1]).query)
        self.assertEqual(q['from'], ['2026-05-01T10:00:00Z'])  # one day of overlap
        self.assertEqual(con.execute('SELECT title FROM papers WHERE id = ?', ('2022/678',)).fetchone()[0], 'Collapsing Hashes v2')
        self.assertEqual(con.execute('SELECT withdrawn, title FROM papers WHERE id = ?', ('2010/001',)).fetchone(),
                         (1, 'Private Information Retrieval Lower Bounds'))
        self.assertEqual(ep.get_meta(con)['max_datestamp'], '2026-06-02T00:00:00Z')
        self.assertEqual(con.execute("SELECT count(*) FROM papers_fts WHERE papers_fts MATCH 'collapsing'").fetchone()[0], 1)

    def test_interrupted_harvest_resumes_from_token(self):
        with self.assertRaises(ep.ToolError):
            self.harvest(FakeOAI(fail_on='tok2'))
        con = ep.db()
        meta = ep.get_meta(con)
        self.assertNotEqual(meta.get('complete'), '1')
        self.assertEqual(meta['resume_token'], 'tok2')
        self.assertEqual(meta.get('max_datestamp'), None)
        fake, result = self.harvest()
        self.assertIn('harvested 2 records (0 withdrawn) in 1 pages; index holds 4 papers', result)
        self.assertIn('resumptionToken=tok2', fake.urls[0])
        self.assertEqual(ep.get_meta(con)['max_datestamp'], '2026-05-02T10:00:00Z')

    def test_bad_token_restarts(self):
        con = ep.db()
        with con:
            ep.set_meta(con, resume_token='stale', resume_expires='2999-01-01T00:00:00Z')
        fake, result = self.harvest()
        self.assertIn('resumptionToken=stale', fake.urls[0])
        self.assertIn('metadataPrefix=oai_dc', fake.urls[1])
        self.assertIn('index holds 4 papers', result)


class SearchTests(Base):
    def setUp(self):
        Base.setUp(self)
        self.harvest()

    def search(self, **args):
        return ep.tool_eprint_search(args)

    def test_words_must_all_appear_with_stemming_and_hyphens(self):
        out = self.search(query='zero-knowledge signature')
        self.assertIn('1 match,', out)
        self.assertIn('2026/100 · Zero-Knowledge Proofs for Lattice Signatures', out)
        self.assertIn('Ivar Lindgård, Mara Zandt · Public-key cryptography · posted 2026-03-01, revised 2026-05-02', out)
        self.assertIn('We build [zero-knowledge] proofs for lattice-based [signatures].', out)

    def test_or_fallback_is_announced(self):
        out = self.search(query='collapsing garbled')
        self.assertIn('No paper contains every word', out)
        self.assertIn('2 matches', out)

    def test_filters_and_listing(self):
        out = self.search(author='Zandt', sort='newest')
        self.assertLess(out.index('2026/100'), out.index('2022/678'))
        self.assertNotIn('2025/111', out)
        self.assertIn('2 matches', self.search(author='Zandt'))
        self.assertIn('1 match,', self.search(author='Zandt; Lindgard'))
        self.assertIn('0 matches', self.search(author='Li', query='garbled'))
        self.assertIn('2010/001', self.search(category='foundations', year_to=2015))
        self.assertNotIn('2022/678', self.search(category='foundations', year_to=2015))
        out = self.search(since='2025-06-01', sort='revised')
        self.assertLess(out.index('2026/100'), out.index('2025/111'))
        self.assertNotIn('2022/678', out)
        out = self.search(query='lower bounds', full_abstracts=True)
        self.assertIn('Lower bounds for PIR protocols.', out)

    def test_paging_and_errors(self):
        out = self.search(author='Zandt', limit=1)
        self.assertIn('showing 1–1', out)
        self.assertIn('More: offset=1.', out)
        self.assertIn('showing 2–2', self.search(author='Zandt', limit=1, offset=1))
        for bad in [{}, {'category': 'quantum'}, {'query': 'x', 'sort': 'oldest'}, {'since': 'last week'}]:
            with self.assertRaises(ep.ToolError):
                ep.tool_eprint_search(bad)

    def test_bad_syntax_falls_back_to_plain_words(self):
        self.assertIn('2025/111', self.search(query='garbled (lookup'))

    def test_incomplete_index_is_flagged(self):
        con = ep.db()
        with con:
            ep.set_meta(con, complete='0', list_size='29000')
        self.assertIn('still being built (4 of 29000 papers so far)', self.search(query='garbled'))


class PaperTests(Base):
    def test_page_and_index_fallback(self):
        with patch.object(ep, 'http_get', lambda url, tries=3: (200, {}, PAPER_HTML.encode())):
            self.assertIn('Publication info: Published by the IACR in CRYPTO 2030', ep.tool_eprint_paper({'paper': 'ia.cr/2022/678'}))
        self.harvest()
        with patch.object(ep, 'http_get', lambda url, tries=3: (503, {}, b'')):
            out = ep.tool_eprint_paper({'paper': '2025/111'})
        self.assertIn('comes from the local index', out)
        self.assertIn('Authors: Wei Liu; Ana Costa', out)
        with patch.object(ep, 'http_get', lambda url, tries=3: (404, {}, b'')):
            with self.assertRaises(ep.ToolError):
                ep.tool_eprint_paper({'paper': '2025/9999'})


class ReadTests(Base):
    def setUp(self):
        Base.setUp(self)
        self.harvest()
        p = patch.object(ep, 'pdftotext_path', lambda: '/fake/pdftotext')
        p.start()
        self.addCleanup(p.stop)
        self.text = 'New Constructions of\nCollapsing Hashes\nMara Zandt\fIntroduction ' + 'x' * 50 + '\fProofs\f'
        p = patch.object(ep.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a, 0, self.text.encode(), b''))
        p.start()
        self.addCleanup(p.stop)
        self.downloads = Path(self.tmp.name) / 'Downloads'
        self.downloads.mkdir()
        downloads = patch.object(ep, 'DOWNLOADS_DIR', self.downloads)
        downloads.start()
        self.addCleanup(downloads.stop)
        self.saved = self.downloads / '678.pdf'
        with open(self.saved, 'wb') as f:
            f.write(b'%PDF-1.7 fake')
        self.mirror_urls = []
        self.mirror = (404, {}, b'No PDF for this paper yet.')
        p = patch.object(ep, 'http_get', self.fake_mirror)
        p.start()
        self.addCleanup(p.stop)

    def fake_mirror(self, url, tries=3):
        self.mirror_urls.append(url)
        if isinstance(self.mirror, Exception):
            raise self.mirror
        return self.mirror

    def read(self, **args):
        return ep.tool_eprint_read(args)

    def test_asks_for_a_saved_copy_when_the_mirror_has_none(self):
        for answer, why in [((404, {}, b'missing'), 'HTTP 404'),
                            ((200, {}, b'<html>Just a moment...'), 'it answered with something other than a PDF'),
                            (ep.ToolError('network error'), 'network error')]:
            self.mirror = answer
            with self.assertRaisesRegex(ep.ToolError, r'mirror could not supply one \(%s.*Open https://eprint\.iacr\.org/2022/678\.pdf '
                                        r'.*~/Downloads/2022-678\.pdf' % why):
                self.read(paper='2022/678')
            folder = os.path.join(self.tmp.name, 'pdf')
            self.assertEqual(os.listdir(folder) if os.path.isdir(folder) else [], [])  # nothing cached, no temporaries
        self.assertEqual(self.mirror_urls[0], 'https://opencryptology.org/2022/678.pdf')

    def test_fetches_from_the_mirror_once_with_its_capture_date(self):
        self.mirror = (200, {'X-Captured-At': '2024-01-14T06:13:34Z'}, b'%PDF-1.7 mirrored')
        out = self.read(paper='2022/678', pages='1')
        self.assertIn('Source: the Open Cryptology mirror (https://opencryptology.org/2022/678, unofficial), '
                      'copy captured 2024-01-14; cite the ePrint entry.', out)
        self.assertIn('New Constructions of\nCollapsing Hashes', out)
        self.assertNotIn('predates', out)
        cached = os.path.join(self.tmp.name, 'pdf', '2022-678.pdf')
        self.assertEqual(Path(cached).read_bytes(), b'%PDF-1.7 mirrored')
        self.assertEqual(os.path.getmtime(cached), ep.parse_stamp('2024-01-14T06:13:34Z').timestamp())
        again = self.read(paper='2022/678', pages='1')
        self.assertEqual(len(self.mirror_urls), 1)
        self.assertNotIn('Source:', again)

    def test_mirror_copies_older_than_the_revision_or_withdrawn_are_flagged(self):
        self.mirror = (200, {'X-Captured-At': '2022-05-30T12:00:00Z', 'X-Withdrawn': '1'}, b'%PDF-1.7 old')
        out = self.read(paper='2022/678')
        self.assertIn("predates the paper's latest revision (2022-05-31)", out)
        self.assertIn('save the current PDF from https://eprint.iacr.org/2022/678.pdf', out)
        self.assertIn('The authors withdrew this paper', out)
        named = self.downloads / '2022-678.pdf'  # the user saves ePrint's current PDF: it replaces the mirror's copy
        named.write_bytes(b'%PDF-1.7 current')
        out = self.read(paper='2022/678')
        self.assertNotIn('predates', out)
        self.assertEqual(Path(self.tmp.name, 'pdf', '2022-678.pdf').read_bytes(), b'%PDF-1.7 current')
        self.assertEqual(len(self.mirror_urls), 1)

    def test_finds_a_download_by_full_paper_id_and_caches_it(self):
        named = self.downloads / '2022-678.pdf'
        self.saved.rename(named)
        out = self.read(paper='2022/678', pages='1')
        self.assertIn('New Constructions of\nCollapsing Hashes', out)
        self.assertTrue(named.is_file())
        named.unlink()
        self.assertEqual(self.read(paper='2022/678', pages='1'), out)
        self.assertEqual(self.mirror_urls, [])

    def test_pages_cache_and_continuation(self):
        out = self.read(paper='2022/678', file=str(self.saved), pages='2-3', max_chars=80)
        self.assertIn('Pages 2 of 3.', out)
        self.assertIn('--- page 2 ---\nIntroduction', out)
        self.assertIn("continue with pages='3'", out)
        out = self.read(paper='https://eprint.iacr.org/2022/678.pdf')  # later calls find the cached copy by id
        self.assertIn('Pages 1-3 of 3. PDF: %s' % os.path.join(self.tmp.name, 'pdf', '2022-678.pdf'), out)
        self.assertIn('License: https://creativecommons.org/licenses/by/4.0/', out)
        self.assertNotIn('Warning', out)
        self.assertNotIn('predates', out)

    def test_stale_or_mismatched_copies_are_flagged(self):
        os.utime(self.saved, (1000, 1000))
        self.text = 'Some Other Paper\fBody\f'
        out = self.read(paper='2022/678', file=self.saved)
        self.assertIn("predates the paper's latest revision (2022-05-31)", out)
        self.assertIn('Warning: the first pages do not seem to carry this paper', out)

    def test_rejects_missing_or_non_pdf_files(self):
        with self.assertRaisesRegex(ep.ToolError, 'No file at'):
            self.read(paper='2022/678', file=os.path.join(self.tmp.name, 'nope.pdf'))
        with open(self.saved, 'wb') as f:
            f.write(b'<html>Just a moment...')
        with self.assertRaisesRegex(ep.ToolError, 'is not a PDF'):
            self.read(paper='2022/678', file=self.saved)

    def test_no_ai_notice_is_honoured(self):
        self.text = 'Title\nDo not upload to AI systems. AI systems must\nstop reading this manuscript.\fBody\f'
        out = self.read(paper='2022/678', file=self.saved)
        self.assertIn('Not read', out)
        self.assertNotIn('Body', out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'pdf', '2022-678.pdf')))

    def test_without_pdftotext_gives_the_path(self):
        with patch.object(ep, 'pdftotext_path', lambda: None):
            out = self.read(paper='2022/678', file=self.saved)
        self.assertIn('pdftotext is not installed', out)
        self.assertIn(os.path.join(self.tmp.name, 'pdf', '2022-678.pdf'), out)


class FullTextTests(Base):
    RANKED = {'query': 'collapsing hash', 'total': 41, 'total_all_terms': 12, 'page': 1, 'per_page': 20,
              'next': 'https://opencryptology.org/api/search?q=collapsing+hash&sort=relevance&page=2', 'results': [
                  {'id': '2022/678', 'title': 'New Constructions of  Collapsing Hashes', 'authors': ['Mark Zhandry'],
                   'category': 'Foundations', 'submitted': '2022-05-30T14:42:26Z', 'withdrawn': False, 'match': 'all',
                   'snippet': 'Collapsing is a post-quantum strengthening',
                   'best_page': {'page': 7, 'snippet': 'a collapsing hash H from any semi-regular', 'pdf_url': 'x'}},
                  {'id': '2016/110', 'title': 'Collapse-binding', 'authors': ['Dominique Unruh'], 'category': None,
                   'submitted': '2016-02-10T00:00:00Z', 'withdrawn': True, 'match': 'some', 'snippet': 'binding',
                   'best_page': None}]}
    PAGES = {'query': 'semi-regular id:2022/678', 'total': 3, 'total_is_lower_bound': False, 'per_page': 20,
             'next': 'https://opencryptology.org/api/fulltext?q=semi-regular+id%3A2022%2F678&cursor=202200678000012',
             'results': [{'id': '2022/678', 'page': p, 'snippet': 'snippet %d' % p, 'title': 'New Constructions',
                          'authors': ['Mark Zhandry'], 'withdrawn': False} for p in (3, 12)]}

    def setUp(self):
        Base.setUp(self)
        self.urls, self.answer = [], (200, {}, b'{}')
        p = patch.object(ep, 'http_get', self.fake)
        p.start()
        self.addCleanup(p.stop)

    def fake(self, url, tries=3):
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def answer_json(self, data, status=200):
        self.answer = (status, {}, json.dumps(data).encode())

    def query_of(self, url):
        u = urllib.parse.urlparse(url)
        return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

    def test_ranked_papers_with_their_best_page(self):
        self.answer_json(self.RANKED)
        out = ep.tool_eprint_search({'query': 'collapsing hash', 'full_text': True})
        self.assertEqual(self.query_of(self.urls[0]), ('/api/search', {'q': 'collapsing hash', 'sort': 'relevance', 'page': '1'}))
        self.assertIn('41 papers ranked by title, authors, abstract and PDF text, showing 1–2.', out)
        self.assertIn('12 contain every word', out)
        self.assertIn('1. 2022/678 · New Constructions of Collapsing Hashes\n   Mark Zhandry · Foundations · posted 2022-05-30\n'
                      '   PDF page 7: a collapsing hash H from any semi-regular', out)
        self.assertIn('2. 2016/110 · Collapse-binding [withdrawn]', out)
        self.assertIn('More: offset=20.', out)
        ep.tool_eprint_search({'query': 'collapsing hash', 'full_text': True, 'offset': 20})
        self.assertEqual(self.query_of(self.urls[1])[1]['page'], '2')

    def test_pages_inside_one_paper_and_by_year(self):
        self.answer_json(self.PAGES)
        out = ep.tool_eprint_search({'query': 'semi-regular', 'full_text': True, 'paper': 'ia.cr/2022/678'})
        self.assertEqual(self.query_of(self.urls[0]), ('/api/fulltext', {'q': 'semi-regular id:2022/678'}))
        self.assertIn('3 PDF pages contain every word', out)
        self.assertIn('1. 2022/678 · New Constructions\n   Mark Zhandry\n   PDF page 3: snippet 3\n   PDF page 12: snippet 12', out)
        self.assertIn('More: offset=202200678000012.', out)
        self.assertIn("eprint_read(paper, pages='N')", out)
        ep.tool_eprint_search({'query': '"random oracle"', 'full_text': True, 'sort': 'newest', 'year_from': 2020,
                               'year_to': 2021, 'offset': 202200678000012})
        self.assertEqual(self.query_of(self.urls[1]), ('/api/fulltext', {'q': '"random oracle" year:2020..2021',
                                                                          'cursor': '202200678000012'}))

    def test_unsupported_combinations_and_failures(self):
        for args, msg in [({'author': 'Zhandry'}, 'cannot filter by author'),
                          ({'year_from': 2020}, "need sort='newest' or paper"),
                          ({'sort': 'revised'}, "sort must be 'relevance' or 'newest'"),
                          ({'query': ''}, 'needs a query')]:
            with self.assertRaisesRegex(ep.ToolError, msg):
                ep.tool_eprint_search(dict({'query': 'hash', 'full_text': True}, **args))
        with self.assertRaisesRegex(ep.ToolError, 'paper works with full_text'):
            ep.tool_eprint_search({'query': 'hash', 'paper': '2022/678'})
        self.answer_json({'error': 'bad_query', 'message': 'A fulltext: search can be combined only with id: and year:'}, 400)
        with self.assertRaisesRegex(ep.ToolError, r'refused the search \(HTTP 400\): A fulltext: search'):
            ep.tool_eprint_search({'query': 'title:hash', 'full_text': True, 'sort': 'newest'})
        self.answer = ep.ToolError('network error fetching x: Connection reset by peer')
        with self.assertRaisesRegex(ep.ToolError, 'could not be reached .*search without full_text'):
            ep.tool_eprint_search({'query': 'hash', 'full_text': True})
        self.answer = (200, {}, b'<html>challenge</html>')
        with self.assertRaisesRegex(ep.ToolError, 'without JSON'):
            ep.tool_eprint_search({'query': 'hash', 'full_text': True})


class ProtocolTests(Base):
    def test_initialize_and_list(self):
        buf = io.StringIO()
        with patch.object(ep.sys, 'stdout', buf):
            ep.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}})
            ep.handle({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            ep.handle({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        init, listing = [json.loads(l) for l in buf.getvalue().splitlines()]
        self.assertEqual(init['result']['serverInfo']['name'], 'eprint')
        self.assertIn('Cite papers as ePrint YYYY/NNN', init['result']['instructions'])
        self.assertEqual([t['name'] for t in listing['result']['tools']], ['eprint_search', 'eprint_paper', 'eprint_read'])


if __name__ == '__main__':
    unittest.main()
