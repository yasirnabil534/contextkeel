# Releasing

The installers and `ckeel upgrade` install from the GitHub tarball of a release
tag, `https://github.com/yasirnabil534/contextkeel/archive/refs/tags/v<version>.tar.gz`.
They never resolve the package by name from PyPI, so a release only exists for
users once its tag is pushed.

1. Update `CHANGELOG.md` under a new version heading.
2. Bump `__version__` in `src/contextkeel/__about__.py`. It is the single
   source of truth for both hatchling and `ckeel --version`.
3. Bump the pinned tag in both installers to match: `CONTEXTKEEL_TAG` in
   `bootstrap/install.sh` and `$Tag` in `bootstrap/install.ps1`.
   `tests/test_install.py` fails until all three agree.
4. Commit, then create and push the tag. Pushing the tag is what creates the
   tarball the installers pin:

   ```sh
   git tag v0.1.0
   git push origin v0.1.0
   ```

5. The Release workflow checks that the tag matches the package version and
   builds the distribution. A smoke job then installs from the tag's tarball in
   a bare container and checks `ckeel --version`.

The workflow also has a PyPI publish job (Trusted Publishing, no stored
token). Installs do not depend on it. Until the `contextkeel` name is claimed
on PyPI by this project, that job fails and nothing should point at PyPI.

To install a build that is not tagged yet, set `CONTEXTKEEL_REF` to any uv
requirement, for example a branch tarball or a local path:

```sh
CONTEXTKEEL_REF=/path/to/contextkeel sh bootstrap/install.sh
```
