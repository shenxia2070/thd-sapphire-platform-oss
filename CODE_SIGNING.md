# Code signing policy

THD Sapphire Platform is applying to the SignPath Foundation. The project has not been approved for signing. Existing downloads have no SignPath signature. This policy applies to future signed releases.

The attribution for releases signed through this program will be “Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/)”.

## Responsibilities

- Author, committer and reviewer: [shenxia2070](https://github.com/shenxia2070). External contributions require maintainer review, including changes to workflows, dependencies and packaging.
- Release and signing approver: [shenxia2070](https://github.com/shenxia2070). Every signing request requires manual approval after reviewing its source revision and build results. Maintainers must enable multi-factor authentication on GitHub and SignPath before signing.

## Scope

Only the Windows launcher built from this repository on a GitHub-hosted Windows runner is a signing candidate. The product name is THD Sapphire Platform. Product and file versions come from `client_update.VERSION`. The [build workflow](.github/workflows/windows.yml) currently tests unsigned builds without publishing them. No signing credentials are required for these checks.

The installer is the same executable under the name `SapphireSetup.exe`. For a signed release, the maintainer must validate the publisher, timestamp and version before making this copy, creating the portable archive and computing the update manifest. A signature does not cover Steam Workshop content, the Dota 2 installation or separate upstream projects. The launcher includes a hash-checked open-source DepotDownloader executable for map downloads. We do not request separate signing of that executable.

See the [privacy policy](PRIVACY.md) and [public downloads](https://github.com/shenxia2070/thd-sapphire-releases/releases). Report unexpected files or signatures in [Issues](https://github.com/shenxia2070/thd-sapphire-platform-oss/issues), without including account information, room codes, private logs or credentials.
