workspace "fbx-ccxt" "The ccxt package for the FBX exchange, and a sample market-maker bot" {
    properties {
        "structurizr.inspection.model.softwaresystem.documentation" "ignore"
        "structurizr.inspection.model.softwaresystem.decisions" "ignore"
    }
    configuration {
        scope softwaresystem
    }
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
            package = container "fbx-ccxt package" "A typed client today (signs, spaces requests, surfaces every refusal); the ccxt exchange class wraps it later" "Python" {
                properties {
                    "patterns" "Adapter: the exchange's API behind ccxt's common interface, so existing ccxt bots work unchanged"
                }
            }
            bot = container "Operator maker bot" "Quotes one level a side around the outside price, arms the cancel-after timer, pulls on any doubt (plan 2)" "Python"
            ci = container "CI" "Checks this README and runs the client and maker tests on every pull request" "GitHub Actions" {
                properties {
                    "ci" "docs, tests"
                }
            }
        }

        maker -> bot "Runs, or writes its own on the package" "Python"
        maker -> pypi "Installs the package from" "pip"
        bot -> package "Arms its timer, places and cancels through" "Python"
        package -> ccxtlib "Extends" "Python class"
        package -> exchange "Sends signed requests" "HTTPS"
        builder -> github "Pushes branches and opens draft pull requests" "git, gh"
        reviewer -> github "Reads each push and reports findings" "read-only"
        owner -> github "Reviews milestones, steers through the Claude Doc" "web"
        github -> ci "Runs on each pull request and main push" "GitHub Actions"
    }

    views {
        systemContext fbxccxt "context" "Who uses fbx-ccxt, what it talks to, and who builds it" {
            include *
            include owner builder reviewer pypi github
            autolayout lr
        }
        container fbxccxt "containers" "What the repo will hold" {
            include *
            autolayout lr
        }
        dynamic fbxccxt "quote" "A maker's quote, step by step" {
            maker -> bot "Starts the bot"
            bot -> package "Arms the timer, then places a quote on each side"
            package -> exchange "Signs and sends each order"
            autolayout lr
        }
        styles {
            element "External" {
                background #eeeeee
            }
        }
    }
}
