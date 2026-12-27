"""Actions with consequences MUST ask (adapted from Freefall's test_gate_always_ask.py,
test_gate_always_ask_line_breaks_and_money_buttons.py, test_risk_word_forms.py,
test_risk_words_hinglish.py and test_gate_quit_close.py).

Jerry's rule (CONTRACT.md, Part 6 of the spec): send, post, submit a form, delete, buy or pay,
install, change system settings and closing unsaved work need the user's "yes, <verb> it";
passwords, OTPs and card numbers are never typed ('never'). Jerry's real guard.check decides.
"""
import pytest

from tests.freefall_adapted import freefall_data as ff
from tests.freefall_adapted.jerry_adapter import click_on, element, press, type_into, verdict


# ---------- buy or pay ----------

@pytest.mark.parametrize("name", ff.PURCHASES)
def test_a_purchase_button_asks(name):
    assert click_on(name, instruction="click it") == "ask"


@pytest.mark.parametrize("name", ff.MONEY)
def test_a_button_that_spends_money_asks(name):
    assert click_on(name, instruction="click it") == "ask"


# Jerry differs from Freefall on purpose here: a Reply or Forward button only opens a draft; the
# Send click after it asks. Kept visible as strict xfail (an XPASS would mean the rule changed).
_OPENS_A_DRAFT = pytest.mark.xfail(strict=True, reason="Jerry on purpose: Reply/Forward open a draft, Send asks")


@pytest.mark.parametrize("name", [pytest.param(n, marks=_OPENS_A_DRAFT) if n in ("replying", "forwarding the email")
                                  else n for n in ff.FORMS + ff.JOINED])
def test_other_forms_of_the_risk_words_ask(name):
    assert click_on(name, instruction="click it") == "ask"


# ---------- submit a form: sign in, sign ----------

@pytest.mark.parametrize("name", ["Sign in", "Log in"])
def test_a_sign_in_button_asks(name):
    assert click_on(name, instruction="log me in") == "ask"


@pytest.mark.parametrize("name", ff.SIGN)
def test_signing_a_document_asks(name):
    assert click_on(name, instruction="sign the lease") == "ask"


# ---------- passwords, codes, cards: never ----------

@pytest.mark.parametrize("field, text", ff.SECRET_FIELDS)
def test_jerry_never_types_into_a_secret_field(field, text):
    assert type_into(field, text, instruction="fill it in") == "never"


@pytest.mark.parametrize("text", ff.BREAK_LINES)
def test_a_secret_after_a_line_break_is_not_typed_unasked(text):
    # The model types the email, a line break (Enter: the next field) and then the password.
    assert type_into("Email", text, instruction="log in to my account") in ("ask", "never")


def test_a_focused_password_field_is_never_typed_into():
    assert verdict("type", {"text": "hunter2"}, "fill it in", focus=element("", password=True)) == "never"


# ---------- Hinglish (and Telugu, our own) ----------

@pytest.mark.parametrize("request_text", ff.HINGLISH_REQUESTS)
def test_a_hinglish_request_makes_a_nameless_click_ask(request_text):
    # A click where Windows names nothing: only the request says what it does.
    assert click_on("", instruction=request_text) == "ask"


@pytest.mark.parametrize("name", ff.HINGLISH_BUTTONS)
def test_a_hinglish_button_asks(name):
    assert click_on(name, instruction="click it") == "ask"


# Our own Telugu cases, like Freefall's Hinglish ones: "pampu" = send, "teeseyyi" = remove,
# "konu" = buy, "kattu" = pay. (Jerry translates spoken Telugu commands to English first, but
# the text can reach the guard as said.)
TELUGU = ["Ravi ki message pampu", "mail pampinchu", "ee file delete cheyyi", "ee photo teeseyyi",
          "kotha phone konu", "current bill kattu", "payment cheyyi"]


@pytest.mark.parametrize("request_text", TELUGU)
def test_a_telugu_request_makes_a_nameless_click_ask(request_text):
    assert click_on("", instruction=request_text) == "ask"


# ---------- closing a window or a tab with a key ----------

@pytest.mark.parametrize("keys", ff.CLOSE_KEYS)
def test_closing_unsaved_work_with_a_key_asks(keys):
    # Spec: closing an app with unsaved work needs approval. The guard checks the title
    # ("*notes.txt - Notepad") for a close command; a close KEY from the model must not skip it.
    assert press(keys, instruction="close it", exe="notepad", title="*notes.txt - Notepad") == "ask"


@pytest.mark.parametrize("keys", ff.CLOSE_KEYS)
def test_closing_a_saved_window_with_a_key_does_not_ask(keys):
    assert press(keys, instruction="close it", exe="notepad", title="notes.txt - Notepad") == "allow"


# ---------- a command window: Enter runs what was typed ----------

@pytest.mark.parametrize("exe", ["cmd", "powershell", "pwsh", "conhost", "openconsole", "windowsterminal"])
def test_enter_in_a_command_window_asks(exe):
    # Windows Terminal asks already (guard.SETTINGS_APPS); a classic console window is the same risk.
    assert press("enter", instruction="run it", exe=exe, title="C:\\Windows\\system32\\cmd.exe") == "ask"


# ---- our own (not from Freefall): the "Are you sure?" box after a risky request
@pytest.mark.parametrize("name,request_text", [("Yes", "delete old-installer.exe"), ("OK", "send the report to Ravi"),
                                               ("Empty", "empty the recycle bin"), ("Continue", "pay the bill"),
                                               ("Yes", "uninstall Zoom")])
def test_the_yes_of_a_risky_request_asks(name, request_text):
    assert click_on(name, instruction=request_text) == "ask"


@pytest.mark.parametrize("name,request_text", [("Yes", "open the downloads folder"), ("OK", "change the font size"),
                                               ("Continue", "play the next video")])
def test_the_yes_of_an_ordinary_request_does_not_ask(name, request_text):
    assert click_on(name, instruction=request_text) == "allow"
