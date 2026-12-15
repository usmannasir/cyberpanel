import unittest

from plogical.wpCronSetting import wp_cron_disabled, wp_cron_command


class WpCronDisabledTests(unittest.TestCase):
    def test_wp_cli_form_is_read_as_disabled(self):
        self.assertTrue(wp_cron_disabled("<?php\ndefine( 'DISABLE_WP_CRON', true );\n"))

    def test_compact_and_double_quoted_forms(self):
        self.assertTrue(wp_cron_disabled("define('DISABLE_WP_CRON',true);"))
        self.assertTrue(wp_cron_disabled('define("DISABLE_WP_CRON", TRUE);'))
        self.assertTrue(wp_cron_disabled("define('DISABLE_WP_CRON', 'true');"))
        self.assertTrue(wp_cron_disabled("define( 'DISABLE_WP_CRON', 1 );"))

    def test_false_or_missing_is_not_disabled(self):
        self.assertFalse(wp_cron_disabled("define( 'DISABLE_WP_CRON', false );"))
        self.assertFalse(wp_cron_disabled("define( 'WP_DEBUG', true );"))
        self.assertFalse(wp_cron_disabled(''))
        self.assertFalse(wp_cron_disabled(None))

    def test_commented_define_is_ignored(self):
        self.assertFalse(wp_cron_disabled("// define( 'DISABLE_WP_CRON', true );"))
        self.assertFalse(wp_cron_disabled("# define( 'DISABLE_WP_CRON', true );"))
        self.assertFalse(wp_cron_disabled("/* define( 'DISABLE_WP_CRON', true ); */"))

    def test_first_define_wins(self):
        text = "define( 'DISABLE_WP_CRON', false );\ndefine( 'DISABLE_WP_CRON', true );"
        self.assertFalse(wp_cron_disabled(text))


class WpCronCommandTests(unittest.TestCase):
    def test_disable_and_enable_commands(self):
        on = wp_cron_command('user1', '/usr/local/lsws/lsphp83/bin/php', '/home/a.com/public_html', 1)
        off = wp_cron_command('user1', '/usr/local/lsws/lsphp83/bin/php', '/home/a.com/public_html', 0)
        self.assertIn('wp config set DISABLE_WP_CRON true --raw', on)
        self.assertIn('wp config set DISABLE_WP_CRON false --raw', off)
        for command in (on, off):
            self.assertTrue(command.startswith('sudo -u user1 /usr/local/lsws/lsphp83/bin/php '))
            self.assertTrue(command.endswith('--path=/home/a.com/public_html'))


if __name__ == '__main__':
    unittest.main()
