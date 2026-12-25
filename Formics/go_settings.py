"""Manual key setup. Saving sends nothing. "Test saved key" sends one tiny request after confirmation."""
import sys
from pathlib import Path
import tkinter as tk
from tkinter import ttk,messagebox

sys.path.insert(0,str(Path(__file__).resolve().parent))
from hads import go_vault

def main():
    root=tk.Tk()
    from hads import theme
    theme.install(root)
    root.title('Formics  /  OpenCode Go key')
    root.resizable(False,False)
    frame=ttk.Frame(root,padding=24)
    frame.pack()
    ttk.Label(frame,text='OpenCode Go Plus',font=('Segoe UI',17,'bold')).pack(anchor='w')
    ttk.Label(frame,text='Save a key in Windows Credential Manager for your account on this PC.\n'
              'Formics will still ask before every paid request. Saving sends nothing.').pack(anchor='w',pady=12)
    field=ttk.Entry(frame,show='*',width=68,exportselection=False)
    field.pack(fill='x')
    note=ttk.Label(frame,text='Saved keys are never displayed here.')
    note.pack(anchor='w',pady=14)
    def change(delete=False):
        if delete and not messagebox.askyesno('Remove Formics key?', 'Remove the saved Formics key from this PC?'):
            return
        try:
            if delete:
                go_vault.remove()
                note.config(text='No key saved. The provider key itself was not revoked.')
            else:
                go_vault.save(field.get())
                note.config(text='Saved as HADS.OpenCode.Go. You can close this window.')
        except ValueError:
            note.config(text='Check the key length and remove whitespace.')
        except OSError:
            note.config(text='Windows Credential Manager could not make the change.')
        finally:
            field.delete(0,'end')
    def test():
        if not messagebox.askyesno('Test saved key?',
                'Send ONE tiny request (at most 16 output tokens) to OpenCode Go with the saved key?\n\n'
                'This uses a negligible amount of Go Plus quota. Only the result category is shown.'):
            return
        import threading
        from hads import go_check
        note.config(text='Testing the saved key...')
        button.state(['disabled'])
        def work():
            try:
                key=go_vault.load()
                result=go_check.check(key) if key else 'No saved key. Save a key first.'
            except (OSError,ValueError):
                result='The saved key could not be read. Save it again.'
            key=None
            root.after(0,lambda:(note.config(text=result),button.state(['!disabled'])))
        threading.Thread(target=work,daemon=True).start()
    ttk.Button(frame,text='Remove saved key',command=lambda:change(True)).pack(side='left')
    button=ttk.Button(frame,text='Test saved key',command=test)
    button.pack(side='left',padx=8)
    ttk.Button(frame,text='Save or replace key',command=change).pack(side='right')
    field.focus_set()
    root.mainloop()

if __name__=='__main__':
    main()
