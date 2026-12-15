"""Owned native MySQL only. Reuse identity-checked owner2 process lifecycle.

No existing service/.env/DB is read or modified. Event evidence is a test double.
"""
from pathlib import Path
import os
import sys
import argparse

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'Tests/TaskQueries.Http.Tests'))
import run_mysql_http_check as owned

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--journal-provider-root',type=Path)
    args=parser.parse_args()
    test='test_deadline_connection.py'
    if args.journal_provider_root is not None:
        provider=args.journal_provider_root
        if not provider.is_absolute() or not provider.is_dir():
            raise ValueError('Explicit absolute reviewed provider directory required')
        os.environ['DEADLINE_REVIEW_PROVIDER_ROOT']=str(provider.resolve(strict=True))
        test='test_deadline_journal_connection.py'
    executable=owned.validate_binary_directory(Path('C:/Program Files/MySQL/MySQL Server 8.2/bin'))
    with owned.owned_runtime() as runtime:
        env={k:v for k,v in os.environ.items() if not k.startswith('MYSQL') and not k.startswith('REMOTEWORK')
             and k not in ('DATABASE_URL','SECRET_KEY')}
        env['PYTHON_DOTENV_DISABLED']='1'
        with owned.OwnedMySQL(executable,runtime,env) as mysql:
            os.environ.update(env)
            os.environ['PYTHON_DOTENV_DISABLED']='1'
            os.environ['MYSQL_TEST_URL']=mysql.url.render_as_string(hide_password=False)
            sys.path.insert(0,str(ROOT/'RemoteWork.Server'))
            import pytest
            result=pytest.main(['-q','-s',str(ROOT/'RemoteWork.Server/tests'/test),
                                '--tb=short','-p','no:cacheprovider'])
            os.environ.pop('MYSQL_TEST_URL',None)
        assert mysql.clean
    print('Owned MySQL stopped; test database and temporary runtime removed.')
    return result

if __name__=='__main__':
    raise SystemExit(main())
