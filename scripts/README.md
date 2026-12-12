# Restore-point utility

The PowerShell 5.1 entry point runs the Bash utility in the default Ubuntu WSL
distro. Run from Windows PowerShell:

```powershell
.\scripts\restore-point.ps1 create
.\scripts\restore-point.ps1 list
.\scripts\restore-point.ps1 restore 20261120T121314Z-a1b2c3d4
```

The action may also be provided explicitly with `-Action`:

```powershell
.\scripts\restore-point.ps1 -Action List
```

If Windows execution policy blocks this unsigned wrapper, inspect the script
and follow local policy; it does not change or bypass execution policy itself.

The default store is `$HOME/restore-points/restaurant-clean`, outside the
checkout, with owner-only permissions. Each point includes the complete
workspace (including ignored files), a custom database dump, a verified online
PostgreSQL base backup using streamed WAL and no replication slot, mounted
media, and SHA256 checksums. A Git bundle is included when the checkout is
clean. Points contain environment files and other potentially sensitive data;
keep the WSL account and its restore-point store protected.

`list` verifies point contents. `restore POINT_ID` verifies and extracts into a
new isolated directory under the store; it never replaces the current checkout
or connects to Docker. Use `--destination PATH` to choose another new directory.

Live replacement is opt-in:

```powershell
.\scripts\restore-point.ps1 restore 20261120T121314Z-a1b2c3d4 --live
```

It accepts only the `restaurant-clean` project on port 8600, takes and verifies
a fresh safety point first, then asks for the exact interactive challenge shown
by the utility. It replaces that project's database and media, and recreates
only web and kitchen worker with migrations bypassed. It retains the database
container and volume and never targets `restaurant-test` or port 8500. If
recovery from the safety point fails, it attempts to leave web and worker
stopped and reports the safety-point location. Do not run live restore as a
test.

# Deployment to the theater

Run `Deploy_Menu.bat` from Windows. It delegates to `Deploy_Restaurant.ps1`;
`Deploy_Restaurant_Remote.sh` must remain beside it. The source Compose project
is `restaurant-clean-fresh` (the new lab), while the remote destination remains
the theater configured in the PowerShell and remote scripts.

Start with **Check only**. Full tests are optional and can be requested by
running `Deploy_Restaurant.ps1 -Mode Update -ValidateOnly -RunTests` from
PowerShell. **Update** sends code and runs migrations on the theater but does
not replace its database or media. **Snapshot** saves the new lab's database
and media locally. **Reset** replaces the theater's database and media with
that snapshot after creating a remote rollback backup; use it only when that
data replacement is intended.

The remote script removes the theater's kitchen-printer worker because that
deployment is configured as a web-only staging site; this was explicitly
approved for the current deployment. It retains rollback backups and tagged
images rather than automatically deleting older ones.
