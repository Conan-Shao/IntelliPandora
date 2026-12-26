# -*- coding: utf-8 -*-
# @Author: SHAO
# @File  : commandmanager.py
# @Time  : 2024-04-17
import sys
from argparse import ArgumentParser
from ipandora.version import get_latest_version
from ipandora.run.cmd import Cmd
from ipandora.utils.error import ConfigError
from ipandora.utils.log import Log
version = get_latest_version()


class CommandManager(object):

    def __init__(self):
        self.ap = ArgumentParser()      # one each: a second manager in the process added every option twice
        self.cmd = Cmd()
        self.init_parser()
        self.args = None

    def parse_args(self):
        self.args = self.ap.parse_args()
        self.execute()

    def add_arguments(self):
        # add common arguments here
        self.ap.add_argument(
            '-v', '--verbosity',
            dest='verbosity',
            help="log verbosity",
            action='count'
        )

        self.ap.add_argument(
            '-V', '--version', dest='version',
            help="print version",
            action='version',
            version=version
        )

    def init_parser(self):
        self.add_arguments()
        _sub = self.ap.add_subparsers(
            help='ipandora support these sub-commands.',
            dest='subcommand')
        self.cmd.load_sub_parsers(_sub, self)

    def get_subparser(self, help_info='sub command'):
        return self.ap.add_subparsers(help=help_info, dest='subcommand')

    def execute(self):
        self.args.logger = self
        if self.args.subcommand is None:
            print(self.ap.format_help(), file=sys.stderr)
            self.fail('ipandora needs a sub-command, see the list above')
        try:
            self.cmd.cmd_map[self.args.subcommand].handle(options=self.args)
        except ConfigError as exc:
            # read when a command first imports the framework, so any of them can meet it
            self.fail(exc)
        except OSError as exc:
            # a path that cannot be read or written: a message, not a traceback. An OSError
            # that names no file (a lost connection, a closed pipe) is not that: it is raised.
            if exc.filename is None or self.args.verbosity:
                raise
            self.fail('{} (ipandora -v {} ... shows the traceback)'.format(exc, self.args.subcommand))

    @classmethod
    def warn(cls, msg):
        """Say it and go on. On stderr: `ipandora mcp` speaks its protocol on stdout."""
        print(Log.red_info(msg), file=sys.stderr)

    @classmethod
    def fail(cls, msg):
        """Say why the command cannot do what was asked, and exit 2: never 0, which says it did."""
        print('  ERROR  {}'.format(msg), file=sys.stderr)
        sys.exit(2)
