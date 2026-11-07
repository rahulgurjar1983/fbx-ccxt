workspace "fbx-ccxt" "The ccxt package for the FBX exchange, and a sample market-maker bot" {
    model {
        maker = person "Market maker" "Quotes on the FBX exchange from its own machine"
        owner = person "Owner" "Rahul: sets direction, approves specs, reviews each milestone"
        builder = person "Builder" "Claude Code: writes the specs, tests and code, and runs the checks"
        reviewer = person "Reviewer" "Codex or DeepSeek: reviews every push adversarially, read-only"

        exchange = softwareSystem "fbx-exchange" "The batch auction exchange and its signed REST API" "External"
        ccxtlib = softwareSystem "ccxt" "The open-source trading library this package plugs into" "External"
        pypi = softwareSystem "PyPI" "Where makers install the package from" "External"
        github = softwareSystem "GitHub" "Hosts the repo, its pull requests and CI" "External"

        fbxccxt = softwareSystem "fbx-ccxt" "The ccxt package for the FBX exchange (milestone 3, 2026-12-05)" {
            package = container "fbx-ccxt package" "A ccxt exchange class: signs requests, maps orders, fills and history to ccxt's types" "Python" {
                properties {
                    "patterns" "Adapter: the exchange's API behind ccxt's common interface, so existing ccxt bots work unchanged"
                }
            }
            bot = container "Sample maker bot" "Under 50 lines: quotes both sides and pulls its quotes on a clock fault" "Python"
            ci = container "CI" "Checks this README on every pull request; ccxt's own test suite joins in milestone 3" "GitHub Actions" {
                properties {
                    "ci" "docs"
                }
            }
        }

        maker -> bot "Runs, or writes its own on the package"
        maker -> pypi "Installs the package from" "pip"
        bot -> package "Places, modifies and cancels through"
        package -> ccxtlib "Extends"
        package -> exchange "Sends signed requests" "HTTPS"
        builder -> github "Pushes branches and opens draft pull requests" "git, gh"
        reviewer -> github "Reads each push and reports findings" "read-only"
        owner -> github "Reviews milestones, steers through the Claude Doc" "web"
        github -> ci "Runs on each push"
    }

    views {
        systemContext fbxccxt "context" "Who uses fbx-ccxt and what it talks to" {
            include *
            autolayout lr
        }
        container fbxccxt "containers" "What the repo will hold" {
            include *
            autolayout lr
        }
        styles {
            element "External" {
                background #eeeeee
            }
        }
    }
}
