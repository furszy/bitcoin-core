#!/usr/bin/env python3
# Copyright (c) The Bitcoin Core developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test that stale key copies are removed from wallets created by previous releases.

A wallet file written by a previous release can hold stale copies of its
records, raw private keys and mkey records included, in the unused space of the
database. Encrypting such a wallet, or changing its passphrase, must leave no
raw private key and no copy of the old mkey record in it.

Previous releases are required by this test, see test/README.md.
"""

from pathlib import Path

from test_framework.messages import ser_string
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import (
    assert_equal,
    assert_greater_than,
)
from test_framework.wallet_util import (
    get_hd_private_key,
    read_master_key_record,
)


class WalletEncryptionCompatibilityTest(BitcoinTestFramework):
    def set_test_params(self):
        self.setup_clean_chain = True
        self.num_nodes = 2
        self.extra_args = [["-nowallet", "-deprecatedrpc=encryptwallet"], ["-nowallet"]]

    def skip_test_if_missing_module(self):
        self.skip_if_no_wallet()
        self.skip_if_no_py_sqlite3()
        self.skip_if_no_previous_releases()

    def setup_nodes(self):
        # Both nodes use the same wallets directory, as the same data directory does across an upgrade
        self.wallets_path = Path(self.options.tmpdir) / "wallets"
        self.wallets_path.mkdir()
        self.add_nodes(self.num_nodes, extra_args=[args + [f"-walletdir={self.wallets_path}"] for args in self.extra_args], versions=[
            None,
            310100,  # Leaves stale copies in the wallet file
        ])
        self.start_nodes()
        self.new_node, self.old_node = self.nodes

    def count_stale_copies(self, wallet_file, secret):
        """Count the copies of secret in the file that are not part of any record."""
        live_copies = self.inspect_sqlite_db(wallet_file, lambda conn: sum(
            value.count(secret) for (value,) in conn.execute("SELECT value FROM main")))
        return wallet_file.read_bytes().count(secret) - live_copies

    def test_encrypt_wallet(self):
        self.log.info("Test that encrypting a wallet created by a previous release leaves no raw private key")
        wallet_name = "encrypt"
        self.old_node.createwallet(wallet_name)
        # Each descriptor stores a copy of the HD root key, so we may see several unencrypted copies
        # if we don't properly clear them during encryption
        privkey = get_hd_private_key(self.old_node.get_wallet_rpc(wallet_name))
        self.old_node.unloadwallet(wallet_name)

        wallet_file = self.wallets_path / wallet_name / "wallet.dat"
        # Check that the old node left a stale copy
        assert_greater_than(self.count_stale_copies(wallet_file, privkey), 0)

        self.new_node.loadwallet(wallet_name)
        self.new_node.get_wallet_rpc(wallet_name).encryptwallet("passphrase")

        # Ensure no dangling key appears in db
        data = wallet_file.read_bytes()
        assert_equal(data.count(privkey), 0)
        # Nor any leftover of a raw key record
        assert_equal(data.count(ser_string(b"walletdescriptorkey")), 0)

    def test_encrypt_wallet_after_downgrade(self):
        self.log.info("Test that encrypting after a downgrade round trip leaves no raw private key")
        wallet_name = "encrypt_after_downgrade"
        wallet_file = self.wallets_path / wallet_name / "wallet.dat"
        self.old_node.createwallet(wallet_name)
        self.old_node.unloadwallet(wallet_name)
        # Upgrade: this version loads the wallet once
        self.new_node.loadwallet(wallet_name)
        self.new_node.unloadwallet(wallet_name)
        # Downgrade: the previous release hands out addresses
        self.old_node.loadwallet(wallet_name)
        old_wallet = self.old_node.get_wallet_rpc(wallet_name)
        for _ in range(20):
            old_wallet.getnewaddress()
        privkey = get_hd_private_key(old_wallet)
        self.old_node.unloadwallet(wallet_name)
        # Check that the previous release left a stale copy again
        assert_greater_than(self.count_stale_copies(wallet_file, privkey), 0)

        self.new_node.loadwallet(wallet_name)
        self.new_node.get_wallet_rpc(wallet_name).encryptwallet("passphrase")
        assert_equal(wallet_file.read_bytes().count(privkey), 0)

    def test_change_passphrase(self):
        self.log.info("Test that changing the passphrase of a wallet encrypted by a previous release leaves no copy of the old mkey record")
        wallet_name = "change_passphrase"
        # Creating an encrypted wallet writes the descriptors after the mkey record,
        # which moves the record around and leaves a stale copy of it.
        self.old_node.createwallet(wallet_name=wallet_name, passphrase="passphrase")
        self.old_node.unloadwallet(wallet_name)

        wallet_file = self.wallets_path / wallet_name / "wallet.dat"
        old_mkey = read_master_key_record(wallet_file)
        # Check that the old node left a stale copy of the mkey record
        assert_greater_than(self.count_stale_copies(wallet_file, old_mkey), 0)

        self.new_node.loadwallet(wallet_name)
        self.new_node.get_wallet_rpc(wallet_name).walletpassphrasechange("passphrase", "new passphrase")
        assert_equal(wallet_file.read_bytes().count(old_mkey), 0)

    def test_change_passphrase_after_downgrade(self):
        self.log.info("Test that changing the passphrase after a downgrade round trip leaves no old mkey record")
        wallet_name = "change_passphrase_after_downgrade"
        wallet_file = self.wallets_path / wallet_name / "wallet.dat"
        self.old_node.createwallet(wallet_name=wallet_name, passphrase="first")
        self.old_node.unloadwallet(wallet_name)
        first_mkey = read_master_key_record(wallet_file)
        # Upgrade: this version loads the wallet once
        self.new_node.loadwallet(wallet_name)
        self.new_node.unloadwallet(wallet_name)
        # Downgrade: the previous release changes the passphrase
        self.old_node.loadwallet(wallet_name)
        self.old_node.get_wallet_rpc(wallet_name).walletpassphrasechange("first", "second")
        self.old_node.unloadwallet(wallet_name)
        # Check that the previous release left a stale copy
        assert_greater_than(self.count_stale_copies(wallet_file, first_mkey), 0)

        self.new_node.loadwallet(wallet_name)
        self.new_node.get_wallet_rpc(wallet_name).walletpassphrasechange("second", "third")
        assert_equal(wallet_file.read_bytes().count(first_mkey), 0)

    def run_test(self):
        self.test_encrypt_wallet()
        self.test_encrypt_wallet_after_downgrade()
        self.test_change_passphrase()
        self.test_change_passphrase_after_downgrade()


if __name__ == '__main__':
    WalletEncryptionCompatibilityTest(__file__).main()
