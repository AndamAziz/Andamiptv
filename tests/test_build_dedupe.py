"""The nightly build must keep a live channel that is listed again in ANOTHER group on purpose."""
import os, subprocess, sys, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def ext(name, group, kind=''):
    return f'#EXTINF:-1 tvg-name="{name}"tvg-id=""tvg-logo=""tvg-chno=""{kind}group-title="{group}":http-referrer="",{name}'

def build(lines, *extra):
    d = tempfile.mkdtemp()
    src, dst = os.path.join(d, 'in.m3u'), os.path.join(d, 'out.m3u')
    open(src, 'w', encoding='utf-8').write('#EXTM3U\n' + '\n'.join(lines) + '\n')
    subprocess.run([sys.executable, os.path.join(ROOT, 'build_playlist.py'), '-i', src, '-o', dst, *extra], check=True, capture_output=True, cwd=ROOT)
    return [l for l in open(dst, encoding='utf-8').read().split('\n') if l and not l.startswith('#')]

class BuildDedupe(unittest.TestCase):
    def test_same_stream_in_two_groups_is_kept(self):
        urls = build([ext('BEIN SPORTS 1', 'BEIN SPORTS AR'), 'https://s.example/bein1.m3u8',
                      ext('BEIN SPORTS 1', 'Sports'), 'https://s.example/bein1.m3u8'])
        self.assertEqual(len(urls), 2)

    def test_same_stream_twice_in_one_group_is_one_entry_only_with_remove(self):
        lines = [ext('News A', 'News'), 'https://s.example/n.m3u8',
                 ext('News A copy', 'News'), 'http://s.example:80/n.m3u8/']
        self.assertEqual(len(build(lines)), 2)                 # never removed without the owner's OK
        self.assertEqual(len(build(lines, '--remove')), 1)

    def test_movies_stay_one_per_stream_only_with_remove(self):
        t = 'tvg-type="movie"'
        lines = [ext('M1', 'Action', t), 'https://v.example/m.mp4', ext('M1', 'Drama', t), 'https://v.example/m.mp4']
        self.assertEqual(len(build(lines)), 2)
        self.assertEqual(len(build(lines, '--remove')), 1)

    def test_malformed_is_kept_by_default(self):
        lines = [ext('Good', 'News'), 'https://s.example/g.m3u8', ext('Bad', 'News'), 'not-a-link']
        self.assertEqual(len(build(lines)), 2)
        self.assertEqual(len(build(lines, '--remove')), 1)

class KeepQualityWords(unittest.TestCase):
    def test_hd_stays_in_the_name_brackets_go(self):
        d = tempfile.mkdtemp()
        src, dst = os.path.join(d, 'in.m3u'), os.path.join(d, 'out.m3u')
        open(src, 'w', encoding='utf-8').write('#EXTM3U\n' + ext('RANYA CITY HD (Backup)', 'Kurdish Channels') + '\nhttps://s.example/r.m3u8\n')
        subprocess.run([sys.executable, os.path.join(ROOT, 'build_playlist.py'), '-i', src, '-o', dst], check=True, capture_output=True, cwd=ROOT)
        names = [l.rsplit(',', 1)[-1] for l in open(dst, encoding='utf-8').read().split('\n') if l.startswith('#EXTINF')]
        self.assertEqual(names, ['RANYA CITY HD'])


class CopyKeepsItsOwnGroup(unittest.TestCase):
    def test_copy_with_a_name_rule_stays_in_the_group_written(self):
        # "nrt" is a Kurdish-Channels keyword, but the owner copied NRT SPORT into Sports on purpose
        urls = build([ext('NRT SPORT', 'Kurdish Channels'), 'https://s.example/nrt.m3u8',
                      ext('NRT SPORT', 'Sports'), 'https://s.example/nrt.m3u8'])
        self.assertEqual(len(urls), 2)
        urls = build([ext('NRT SPORT', 'Kurdish Channels'), 'https://s.example/nrt.m3u8',
                      ext('NRT SPORT', 'Sports'), 'https://s.example/nrt.m3u8'])
        self.assertEqual(len(urls), 2)   # and a second nightly run changes nothing


class OwnersGroupIsKept(unittest.TestCase):
    def test_channel_in_a_real_group_is_not_moved_by_keywords(self):
        # "MBC1 HD" matches no Arabic keyword, "Sport 24 News" has "news"/"sport" words: both stay where the owner put them
        urls = build([ext('MBC1 HD', 'Arabic TV'), 'https://s.example/mbc1.m3u8',
                      ext('Sport 24 News', 'Arabic TV'), 'https://s.example/s24.m3u8',
                      ext('FTV', 'Latin America & Spain'), 'https://s.example/ftv.m3u8'])
        self.assertEqual(len(urls), 3)
        d = tempfile.mkdtemp()
        src, dst = os.path.join(d, 'in.m3u'), os.path.join(d, 'out.m3u')
        open(src, 'w', encoding='utf-8').write('#EXTM3U\n' + '\n'.join([
            ext('MBC1 HD', 'Arabic TV'), 'https://s.example/mbc1.m3u8',
            ext('Sport 24 News', 'Arabic TV'), 'https://s.example/s24.m3u8',
            ext('FTV', 'Latin America & Spain'), 'https://s.example/ftv.m3u8',
            ext('Al Jazeera News', 'Uncategorized'), 'https://s.example/aj.m3u8',
            ext('Some Sport HD', 'My Own Weird Group'), 'https://s.example/x.m3u8']) + '\n')
        subprocess.run([sys.executable, os.path.join(ROOT, 'build_playlist.py'), '-i', src, '-o', dst], check=True, capture_output=True, cwd=ROOT)
        g = {l.rsplit(',', 1)[-1].strip(): l.split('group-title="')[1].split('"')[0] for l in open(dst, encoding='utf-8') if l.startswith('#EXTINF')}
        self.assertEqual(g['MBC1 HD'], 'Arabic TV')
        self.assertEqual(g['Sport 24 News'], 'Arabic TV')
        self.assertEqual(g['FTV'], 'Latin America & Spain')
        self.assertNotEqual(g['Al Jazeera News'], 'Uncategorized')      # Uncategorized still gets a group by keywords
        self.assertNotEqual(g['Some Sport HD'], 'My Own Weird Group')   # an unknown group is still re-categorized


if __name__ == '__main__':
    unittest.main()
