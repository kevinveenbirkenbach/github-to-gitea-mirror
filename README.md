# GitHub to Gitea Mirror 🚀🔄

[![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub%20Sponsors-blue?logo=github)](https://github.com/sponsors/kevinveenbirkenbach) [![Patreon](https://img.shields.io/badge/Support-Patreon-orange?logo=patreon)](https://www.patreon.com/c/kevinveenbirkenbach) [![Buy Me a Coffee](https://img.shields.io/badge/Buy%20me%20a%20Coffee-Funding-yellow?logo=buymeacoffee)](https://buymeacoffee.com/kevinveenbirkenbach) [![PayPal](https://img.shields.io/badge/Donate-PayPal-blue?logo=paypal)](https://s.veen.world/paypaldonate)

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](./LICENSE) [![Python Version](https://img.shields.io/badge/Python-3.x-blue.svg)](https://www.python.org/) [![GitHub Stars](https://img.shields.io/github/stars/kevinveenbirkenbach/github-to-gitea-mirror)](https://github.com/kevinveenbirkenbach/github-to-gitea-mirror/stargazers)

**GitHub to Gitea Mirror** keeps a copy of all your GitHub repositories on your own Gitea server. If GitHub is ever gone, your code is still there.

## 🔧 What it does

- **Every repository of your account:** public ones become public mirrors, private ones become private mirrors. Forks are included, repositories of an organisation are not.
- **Always up to date:** Gitea fetches new commits by itself. This tool only sets the mirrors up.
- **Visibility follows:** when a repository becomes private on GitHub, the next run makes its mirror private, before it does anything else. When it becomes public, the mirror follows as soon as it holds the newest commit and no branch or tag that GitHub does not show.
- **Nothing private gets public by accident:** a public mirror whose repository is gone from GitHub, renamed or private becomes private. A mirror that holds an older repository of the same name is never published, only reported.
- **A real check:** `check` compares the newest commit of the default branch on both sides. It does not trust the date Gitea shows, because Gitea renews that date after a failed update as well.
- **Nothing is deleted:** a mirror stays when its repository disappears from GitHub. A repository on Gitea that is no mirror of yours is never touched; a public copy of something that is not public on GitHub is named.

Issues, pull requests and releases are not copied. A public mirror of an address with another GitHub name is taken for somebody else's, also when the name was yours once. `check` looks at the default branch only.

## 🚀 Installation

Install it with [Kevin's Package Manager](https://github.com/kevinveenbirkenbach/package-manager):

```bash
pkgman install gigimi
```

You need Python 3.11 or newer and two packages:

```bash
pip install -r requirements.txt
```

## 🛠️ Setup

Create a file named `.env` in the folder of the tool, or set the same names in the environment:

```bash
GITHUB_USER=your_github_username
GITHUB_TOKEN=your_github_token
GITEA_URL=https://git.example.org
GITEA_USER=your_gitea_username
GITEA_TOKEN=your_gitea_token
```

| Key | What it needs |
| --- | --- |
| `GITHUB_TOKEN` | A token that can **only read**, for **all repositories**: `Contents` and `Metadata`. |
| `GITEA_TOKEN` | `repository`: read and write, `user`: read. |

Gitea has to fetch private repositories itself, so it stores the GitHub token for them. It never gets the token for a repository that was always public.

## ▶️ Usage

```bash
python main.py                 # create what is missing, correct the visibility
python main.py check           # change nothing, name everything that is wrong
python main.py --public-only   # leave private repositories out, needs no GITHUB_TOKEN
```

| It ends with | Meaning |
| --- | --- |
| 0 | `check`: every repository has a current mirror. `mirror`: everything that was to do is done. |
| 1 | Something is wrong. The lines above say what. |
| 2 | A setting is missing or unsafe. |

`mirror` does not look whether a mirror is out of date. Only `check` does, so run `check` every day and let it warn you.

`check` forgives a mirror for missing the pushes of the last 24 hours, and nothing older. Change that with `--max-age HOURS`. It reads the last 100 pushes; after more than that in one day it calls the mirror out of date.

Without a `GITHUB_TOKEN` GitHub answers only about 60 questions an hour, so `check --public-only` is good for about 50 repositories.

Some tokens do not tell how many private repositories you have. Then name the number yourself with `--private NUMBER`, so that a token that shows too few is noticed.

## 🩺 When a mirror is out of date

Open the repository on Gitea, go to *Settings*, *Mirror Settings*, and enter a new GitHub token. The old one has probably expired. An older Gitea also needs this when a repository was public and is private now, and so does every mirror that `--public-only` made private, because Gitea got no token for it.

## 🙌 Acknowledgements

- Developed with guidance from [ChatGPT](https://chat.openai.com/).  
- Inspired by the need to maintain repository consistency across platforms.

## 🖋️ Author

**Kevin Veen-Birkenbach**  
- 📧 [kevin@veen.world](mailto:kevin@veen.world)  
- 🌐 [https://www.veen.world/](https://www.veen.world/)

## 📜 License

This project is licensed under the GNU Affero General Public License v3.0. Please refer to the [LICENSE](./LICENSE) file for details.

---

Happy mirroring! 🎉🔄
