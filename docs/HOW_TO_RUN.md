# Running Gate Pass on your PC

This uses a pretend Firebase with test people. **The real data is never touched**, and everything is forgotten when you stop it.

## Once

Install [Python 3.12 or newer](https://www.python.org/downloads/), [Node.js](https://nodejs.org/) and [Java 21 or newer](https://adoptium.net/). Then open a terminal in this folder (`GP CLOUD`) and run:

```
python -m pip install -r requirements.txt
```

## Start the app

```
python run_local.py
```

1. Wait for **Gate Pass is ready**, then open <http://localhost:8080>.
2. Press **Sign in with Google**. A test window opens instead of the real Google one.
3. Choose a person. There are no passwords.

| Role | Email | What they can do |
|---|---|---|
| Admin | `admin@gatepass.test` | Everything, including adding and removing staff |
| Principal | `principal@gatepass.test` | Book visitors, see all visits and reports |
| Faculty | `faculty.cse@gatepass.test`, `faculty.it@gatepass.test` | Book visitors, see their own bookings |
| Security | `security@gatepass.test` | Enter visitors, take photos, print passes, check out |

Press **Ctrl+C** in the terminal to stop it.

## Run the tests

```
python run_local.py test
```

Every line should start with **PASS**.
