"""The approval card: what Jerry wants to do, in full, with Approve and Don't buttons.

    Jerry needs your approval                       52 s
    Should I send it?
    To:          colleague <colleague@example.com>
    Subject:     project update
    [ the whole body, scrollable ]
    Attachments: none (the text of project_update.txt is in the body)
    Say "yes, send it" or press Approve.        [ Approve ]  [ Don't ]

- Left out of every screen capture (like the overlay): the model never sees it.
- The executor refuses every click inside it (agent/core/guard.py card_rect), and
  approval.button() ignores a press while the agent's own mouse is busy: only a person approves.
- It never takes the focus: the window you work in stays in front.
"""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont

from agent.contracts import now
from agent.core import guard
from jerry import win

WIDTH = 480  # logical px
BACK, EDGE, TEXT, DIM, OK, NO = "#16181d", "#ff9f43", "#f2f4f8", "#8a8f98", "#3ddc84", "#ff5252"


class Card:
    def __init__(self, root: tk.Tk, scale: float, top: int, on_answer) -> None:
        self.s, self.top, self.on_answer = scale, top, on_answer
        self.shown: dict | None = None
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.config(bg=BACK, highlightthickness=2, highlightbackground=EDGE)
        p = self.px
        self.font = tkfont.Font(family="Segoe UI", size=-p(13))
        self.bold = tkfont.Font(family="Segoe UI Semibold", size=-p(14))
        pad = {"padx": p(14), "pady": p(2), "anchor": "w"}
        head = tk.Frame(self.window, bg=BACK)
        head.pack(fill="x", pady=(p(10), 0))
        tk.Label(head, text="Jerry needs your approval", font=self.bold, fg=EDGE, bg=BACK).pack(side="left", padx=p(14))
        self.clock = tk.Label(head, font=self.font, fg=DIM, bg=BACK)
        self.clock.pack(side="right", padx=p(14))
        self.question = tk.Label(self.window, font=self.bold, fg=TEXT, bg=BACK, justify="left", wraplength=p(WIDTH - 30))
        self.question.pack(**pad)
        self.lines = tk.Label(self.window, font=self.font, fg=TEXT, bg=BACK, justify="left", wraplength=p(WIDTH - 30))
        self.lines.pack(**pad)
        self.body = tk.Text(self.window, height=8, width=1, font=self.font, fg=TEXT, bg="#22252c", relief="flat",
                            wrap="word", padx=p(8), pady=p(6))
        self.after_body = tk.Label(self.window, font=self.font, fg=DIM, bg=BACK, justify="left",
                                   wraplength=p(WIDTH - 30))
        foot = tk.Frame(self.window, bg=BACK)
        foot.pack(side="bottom", fill="x", pady=p(10))
        self.hint = tk.Label(foot, font=self.font, fg=DIM, bg=BACK)
        self.hint.pack(side="left", padx=p(14))
        tk.Button(foot, text="Don't", font=self.bold, fg=TEXT, bg=NO, relief="flat", padx=p(12),
                  command=lambda: self.answer(False)).pack(side="right", padx=(p(6), p(14)))
        tk.Button(foot, text="Approve", font=self.bold, fg=BACK, bg=OK, relief="flat", padx=p(12),
                  command=lambda: self.answer(True)).pack(side="right")
        self.window.update_idletasks()
        self.hwnd = win.top_window(self.window.winfo_id())
        win.set_overlay_style(self.hwnd, False)  # never takes the focus, no taskbar button
        self.hidden = win.hide_from_capture(self.hwnd)

    def px(self, logical: float) -> int:
        return round(logical * self.s)

    def answer(self, approve: bool) -> None:
        if self.shown is not None:
            self.on_answer(approve)

    def update(self, approval: dict | None) -> None:
        """Every tick: show, change or hide the card. Draw again only when the request changed."""
        if approval is None:
            if self.shown is not None:
                self.shown = None
                guard.card_rect = None
                self.window.withdraw()
            return
        if approval is not self.shown:
            self.shown = approval
            self.draw(approval)
        left = max(0, round(approval["until"] - now()))
        self.clock.config(text=f"{left} s")

    def draw(self, a: dict) -> None:
        details = dict(a.get("details") or {})
        self.question.config(text=a.get("question", ""))
        body = details.pop("body", None)
        attachments = details.pop("attachments", None)
        details.pop("cut", None)
        self.lines.config(text="\n".join(f"{k.title()}:  {v}" for k, v in details.items() if v not in ("", None)))
        self.body.pack_forget()
        self.after_body.pack_forget()
        if body is not None:
            self.body.config(state="normal")
            self.body.delete("1.0", "end")
            self.body.insert("1.0", body)
            self.body.config(state="disabled")  # read-only: what you approve is what is sent
            self.body.pack(fill="x", padx=self.px(14), pady=self.px(4))
            self.after_body.config(text=f"Attachments:  {attachments}" + ("\nThe file was long: the body was cut."
                                                                           if a.get("details", {}).get("cut") else ""))
            self.after_body.pack(padx=self.px(14), anchor="w")
        self.hint.config(text=f'Say "{a.get("phrase", "")}" or press Approve.')
        self.window.update_idletasks()
        w, h = self.px(WIDTH), self.window.winfo_reqheight()
        x = (self.window.winfo_screenwidth() - w) // 2
        self.window.geometry(f"{w}x{h}+{x}+{self.top}")
        self.window.deiconify()
        win.put_on_top(self.hwnd)
        self.window.update_idletasks()
        guard.card_rect = (x, self.top, x + w, self.top + h)  # the executor never clicks in here
