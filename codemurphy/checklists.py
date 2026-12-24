"""Built-in review checklists, chosen by the files of each batch (review.checklists).

Each one says what tends to break in that language and which claims are usually wrong, so the reviewer checks
them before it reports. They complement review.rules, which always come from the project.
"""
from .config import match_path

CHECKLISTS = (
    ("typescript", ("**/*.ts", "**/*.tsx", "**/*.mts", "**/*.cts", "**/*.js", "**/*.jsx", "**/*.mjs", "**/*.cjs"),
     ("A promise that is neither awaited, returned nor handled, and await inside a loop over unbounded input.",
      "|| used as a default where 0, '' or false are valid; ?. or ! that hides a value the next line needs.",
      "as, any or JSON.parse letting unvalidated external data through as a typed value.",
      "Mutation of a shared array or object (sort, reverse, splice, push) that the caller still uses.",
      "Listeners, timers, streams and subscriptions opened without a matching cleanup on every path."),
     ("Before claiming a value may be null or undefined, check its declared type and the guards above it.",
      "Before claiming an error is unhandled, look for the listener, the catch or the wrapper in the same file.",
      "Do not report type errors, duplicate imports or unused names: the compiler and the linter already do.")),
    ("react", ("**/*.tsx", "**/*.jsx"),
     ("An effect whose dependencies miss a value it reads, or change on every render and make it loop.",
      "State updated from a stale closure, or after an await when a newer request already answered.",
      "Hooks called conditionally, and list keys built from the index when items are reordered or removed.",
      "Server and client code mixed: browser APIs while rendering on the server, or secrets reaching the client."),
     ("Do not suggest useMemo or useCallback without a measured or evident cost.",)),
    ("python", ("**/*.py", "**/*.pyi"),
     ("Mutable default arguments, and late binding of loop variables in closures.",
      "except that swallows an error the caller needs, or is broad enough to hide a bug.",
      "Files, locks, connections and subprocesses not released when an exception is raised; calls without timeout.",
      "Naive and aware datetimes mixed; float used for money; bytes and str mixed.",
      "Blocking calls inside async functions, and tasks created without keeping a reference."),
     ("Before claiming a name is undefined or an argument is wrong, read the definition and the imports.",)),
    ("rust", ("**/*.rs",),
     ("unwrap, expect, indexing or arithmetic that panics or overflows on external input.",
      "A lock guard held across .await, or two locks taken in different orders.",
      "Errors dropped with let _ or .ok() on a path where the caller must know.",
      "unsafe blocks whose stated invariant the change no longer keeps."),
     ("Do not report borrow, lifetime or type errors: code that reaches review is compiled in CI.",)),
    ("go", ("**/*.go",),
     ("Errors ignored or shadowed, and a deferred Close whose error matters on writes.",
      "Goroutines that can block forever, and contexts not propagated or not cancelled.",
      "Maps or slices shared between goroutines without synchronization; append aliasing the caller's slice."),
     ("Loop variables are per iteration since Go 1.22: check the version in go.mod before reporting capture.",)),
    ("jvm", ("**/*.java", "**/*.kt", "**/*.kts"),
     ("Null reaching a dereference across a Java and Kotlin boundary; Optional.get without a check.",
      "Resources not closed on exceptions; transactions that do not cover every write they must.",
      "Shared mutable state used by several threads; equals without hashCode."),
     ("Check annotations and callers before claiming a parameter may be null.",)),
    ("sql", ("**/*.sql", "**/migrations/**"),
     ("A migration that locks or rewrites a large table, or adds NOT NULL without a default to existing rows.",
      "A column or table dropped or renamed while the deployed version still uses it.",
      "UPDATE or DELETE without the intended filter; queries without tenant isolation where the schema has it.",
      "NULL in NOT IN, joins that multiply rows before an aggregate, missing uniqueness for an upsert."),
     ("Read the current schema before claiming that a column, index or constraint is missing.",)),
    ("shell", ("**/*.sh", "**/*.bash"),
     ("Unquoted variables holding paths or external input; rm or mv on a variable that can be empty.",
      "Failures hidden by a pipe, a subshell or || true where the script must stop."),
     ("Check for set -e, -u and pipefail at the top before claiming that a failure is ignored.",)),
    ("github-actions", (".github/workflows/*.yml", ".github/workflows/*.yaml", "**/action.yml", "**/action.yaml"),
     ("Untrusted event text (titles, branch names, bodies) expanded with ${{ }} inside run.",
      "pull_request_target or workflow_run that checks out or executes code from the pull request.",
      "Permissions wider than the job needs, and third-party actions not pinned to a commit SHA.",
      "needs, if or outputs that refer to a job, step or matrix value this change renamed or removed."),
     ("Read the whole workflow before claiming that a job, a matrix entry or an input exists or is missing.",)),
    ("docker", ("**/Dockerfile", "**/Dockerfile.*", "**/*.dockerfile", "**/docker-compose*.yml", "**/compose*.yml",
                "**/docker-compose*.yaml", "**/compose*.yaml"),
     ("Secrets passed through ARG, ENV or COPY that stay in a layer.",
      "Files or users that the final stage needs and does not copy or create; ports exposed beyond the host."),
     ()),
)


def checklists_for(paths):
    """The checklists that apply to these files, as policy for the prompt."""
    paths = sorted(set(paths))
    selected = []
    for name, patterns, look_for, before in CHECKLISTS:
        matched = [pattern for pattern in patterns if any(match_path(path, pattern) for path in paths)]
        if matched:
            selected.append({"name": name, "paths": matched, "look_for": list(look_for),
                             **({"before_reporting": list(before)} if before else {})})
    return selected
