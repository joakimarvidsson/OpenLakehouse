import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo
    from openlakehouse_sdk.notebook import connect

    return connect, mo


@app.cell
def _(connect):
    olh = connect()
    return (olh,)


if __name__ == "__main__":
    app.run()
