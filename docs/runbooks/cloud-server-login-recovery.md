<!-- authority:non-specification -->

# Get back into a server after the login is lost

Use this when no registered security key opens a server any more. It puts a new public key on the server through the provider's rescue system.
Every cell on that server is off from step 3 to step 7. On the K3s server the restart also stops the control plane and the public way in, so every cell on every server is off for that time.

The steps fit the servers that Terraform creates at the cloud provider. A dedicated server has another rescue system and no provider firewall in this repository. Before you turn the rescue system on there, check on its website which addresses may reach its SSH port.

**Not tried yet.** Task 4.4 of `make-cloud-cells-operator-resistant` needs one trial on a temporary server before the touch becomes mandatory. Record the time of each step there.

## Before you start

- Try the second registered key first, from a second computer.
- Only the owner of the provider account can do this. An agent has no login to the provider's website.
- You need the owner's login with its second factor, and a new security key.
- On your own computer, create the key pair of the new security key. Keep the public line at hand:
  `ssh-keygen -t ed25519-sk -O verify-required -f ~/.ssh/exomem-node-new`

## Steps

1. Write down the reason and the start time in the private incident record.
2. On the provider's website, open the server and turn on the rescue system for the next start. Copy the temporary root password. It is shown once.
3. Restart the server from the website. The restart stops every cell on it.
4. Open the website's console and sign in as `root` with the temporary password. On a server from Terraform the rescue system's SSH port stays closed, because the provider firewall admits no public SSH.
5. Find the system disk and mount it. The attached cell volumes are encrypted: do not open or mount them.

   ```bash
   lsblk -o NAME,SIZE,FSTYPE,LABEL
   mount /dev/<system partition> /mnt
   ls -l /mnt/home/exomem-admin/.ssh/authorized_keys /mnt/root/.ssh/authorized_keys
   ```

   The second file matters too. The provider puts its SSH key entry there when it creates the server, and `root` can log in with that key. It can be missing.
6. Save a copy of both files. In the administrator's file, replace the line of every lost key with the new public line. In `root`'s file, remove every lost key. Skip `root`'s file when it is missing. Check the owner and the mode, then unmount:

   ```bash
   cp -p /mnt/home/exomem-admin/.ssh/authorized_keys /mnt/root/administrator-keys.before
   cp -p /mnt/root/.ssh/authorized_keys /mnt/root/root-keys.before
   nano /mnt/home/exomem-admin/.ssh/authorized_keys
   nano /mnt/root/.ssh/authorized_keys
   stat -c '%U %a %n' /mnt/home/exomem-admin/.ssh/authorized_keys /mnt/root/.ssh/authorized_keys
   umount /mnt
   ```

   Expect mode `600`. The owner can show as a number, because the rescue system does not know the user.
7. Restart the server from the website. It starts its own system again, because the rescue system applies to one start.
8. Log in over the private network with the new key. Touch it when it asks.
9. Check that every cell pod is ready and that cellctl reports no error. Use the routine reader of [Cloud operator access](cloud-operator-access.md).
10. In the Ansible inventory, replace every lost key with the new public line in `base_administrator_authorized_keys`. Do this before any run of the base role. The role writes the whole administrator file from that list, so a run with the old list locks you out again.
11. All servers take the same list, so the lost key is still on the others. Repeat steps 2 to 9 on each server that no key of yours opens. Take one server at a time.
12. Run the base role on every server, as the administrator: generate the inventory with `--user exomem-admin`. The generator uses `root` by default, and `root` may have no key left. The role does not touch `root`'s file. Read both files on each server, and remove the lost key where it is still there.
13. If the lost key is the one in the provider's SSH key entry, every new server would get it for `root`. Do not change that entry in Terraform alone: a changed key can make Terraform plan new servers. Plan it first, and stop if the plan replaces a server. Until it is changed, remove the key from `root`'s file on each new server.
14. When every server is checked, delete the two copies of step 6.

## Undo

Steps 2 to 5 change nothing on the disk. To stop before step 6, unmount the disk and restart the server.
If the server does not start after step 7, turn the rescue system on again and compare both files with their copies in `/mnt/root/`.
