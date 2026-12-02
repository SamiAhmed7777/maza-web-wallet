#!/usr/bin/env python3
"""Mutation check: prove each regression test actually guards its fix.

For every entry below the fix is reverted, the guarding test is run, and the
result is recorded. A test that still passes with the bug present is not a pin,
and this script says so.

The mutations are applied to a COPY of the package and tests inside a private
temporary directory — the real checkout is never written to, so this runs on a
read-only tree.

Usage: python3 scripts/mutation_check.py   (exit 0 = every mutant caught)
"""

import os
import shutil
import subprocess
import sys
import tempfile

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MUTANTS = [
    (
        "history attributes a stranger's spending to the wallet",
        "maza_rot/store.py",
        '            if row["spent_by"] and any(a in ours for a in self._output_addresses(row)):',
        '            if row["spent_by"]:',
        "tests.test_maza_rot.TestJudgeFindings."
        "test_external_output_spent_elsewhere_is_not_wallet_history",
    ),
    (
        "zeroconf trusts any confirmed transaction",
        "maza_rot/service.py",
        """            if matched:
                base.update({"status": "CONFIRMED", "confirmed": True,
                             "blockHeight": confirmed["height"]})
            elif paid:""",
        """            if True:
                base.update({"status": "CONFIRMED", "confirmed": True,
                             "blockHeight": confirmed["height"]})
            elif paid:""",
        "tests.test_maza_rot.TestJudgeFindings.test_confirmed_zeroconf_checks_address_and_amount",
    ),
    (
        "status crashes without a node",
        "maza_rot/service.py",
        """        if self.node is None:
            return None
        try:""",
        "        try:",
        "tests.test_maza_rot.TestJudgeFindings.test_status_works_without_a_node",
    ),
    (
        "registration trusts an unsigned proxy answer",
        "maza_rot/registration.py",
        """        if not isinstance(data, dict) or not isinstance(data.get("mac"), str):
            return False
        return hmac.compare_digest(self.response_mac(data), data["mac"])""",
        """        return True""",
        "tests.test_maza_rot.TestRegistrationMac.test_tampered_status_is_rejected",
    ),
    (
        "heartbeat trusts a tampered signed answer",
        "maza_rot/registration.py",
        """        if signed and not self.verify_response(data):""",
        """        if False and not self.verify_response(data):""",
        "tests.test_maza_rot.TestHeartbeatTrust.test_tampered_heartbeat_is_ignored",
    ),
]


def run(root, test):
    completed = subprocess.run([sys.executable, "-m", "unittest", test],
                               cwd=root, capture_output=True, text=True)
    return completed.returncode


def stage_copy():
    """Copy the package, tests and the files the tests read into a temp tree."""
    root = tempfile.mkdtemp(prefix="maza-mutants-")
    shutil.copytree(os.path.join(SOURCE_ROOT, "maza_rot"), os.path.join(root, "maza_rot"))
    shutil.copytree(os.path.join(SOURCE_ROOT, "tests"), os.path.join(root, "tests"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    # TestDeploymentDocumentation validates the documented environment file.
    shutil.copytree(os.path.join(SOURCE_ROOT, "deploy"), os.path.join(root, "deploy"))
    return root


def main():
    try:
        root = stage_copy()
    except OSError as error:
        print("cannot create a temporary working copy: %s" % error)
        return 2

    failures = 0
    print("mutation check — a mutant is CAUGHT when its guarding test fails")
    print("(mutations applied to a copy at %s)\n" % root)
    try:
        for label, path, fixed, broken, test in MUTANTS:
            target = os.path.join(root, path)
            source = open(target).read()
            if source.count(fixed) != 1:
                print("SETUP ERROR %-55s anchor not found once in %s" % (label, path))
                failures += 1
                continue
            try:
                open(target, "w").write(source.replace(fixed, broken))
                code = run(root, test)
            finally:
                open(target, "w").write(source)      # restore from memory
            caught = code != 0
            print("%-9s %-55s %s" % ("CAUGHT" if caught else "MISSED", label,
                                     test.split(".")[-1]))
            if not caught:
                failures += 1

        control = run(root, "tests.test_maza_rot")
        print("\ncontrol run with every fix in place: %s"
              % ("PASS" if control == 0 else "FAIL"))
        if control != 0:
            failures += 1
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n%d mutant(s) missed" % failures if failures else "\nall mutants caught")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
