"""The sim and toolchain versions `scryer sim build` installs.

The sim reads its own item database (vendor/forever/assets/database), not the
game client's data, and is versioned by the wowsims commit, not by the WoW
build. Every sim result records the sha it was simmed on; moving SIM_PIN marks
older results stale.

Toolchain hashes are the ones go.dev and the protobuf GitHub release publish
for these exact files; the build refuses any download that differs.
"""

SIM_REPO_URL = "https://github.com/wowsims/forever.git"
SIM_SITE = "https://www.wowsims.com/forever/"
SIM_PIN = "f93a49063371fca6ffd103c916e86085a5de4e9d"

GO_VERSION = "1.27.3"
GO_ZIP = {"name": "go1.27.3.windows-amd64.zip",
          "url": "https://go.dev/dl/go1.27.3.windows-amd64.zip",
          "sha256": "f26081f438319757f8a1b46d7d0b2c5ec7583d4038e485e0aa725cfde7885fff"}
PROTOC_VERSION = "36.2"     # the version the sim's CI pins
PROTOC_ZIP = {"name": "protoc-36.2-win64.zip",
              "url": "https://github.com/protocolbuffers/protobuf/releases/download/v36.2/protoc-36.2-win64.zip",
              "sha256": "f0c128dc0d8492eceece83bb459a4c0e316764b929ffbf1aa416357fd644edd3"}
# Matches google.golang.org/protobuf in the sim's go.mod.
PROTOC_GEN_GO_VERSION = "v1.36.12"
