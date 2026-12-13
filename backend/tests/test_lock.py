from concurrent.futures import ThreadPoolExecutor
from unittest import skipUnless

from django.db import connection, connections
from django.test import TransactionTestCase

from monitor.identity import DomainError
from monitor.services import exclusive


@skipUnless(connection.vendor == "postgresql", "PostgreSQL advisory locks")
class LockTests(TransactionTestCase):
    def test_independent_database_session_cannot_enter_exclusive_workflow(self):
        def probe():
            try:
                with exclusive():
                    return None
            except DomainError as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with exclusive():
                self.assertEqual(executor.submit(probe).result(timeout=5), "BUSY")
            self.assertIsNone(executor.submit(probe).result(timeout=5))
