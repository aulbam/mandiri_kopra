import streamlit as st
from kopra_parser import convert_pdf_bytes_to_excel_bytes

st.set_page_config(page_title="KOPRA PDF → Excel", layout="centered")

st.title("Rekening KOPRA Mandiri PDF → Excel")
st.write("Konverter ini dibuat dengan semangat dari Maulana utk Etikon.")
st.write("Upload rekening koran Kopra Mandiri (PDF), lalu download Excel. Log debug juga bisa diunduh.")

uploaded = st.file_uploader("Upload PDF", type=["pdf"])

if uploaded:
    pdf_bytes = uploaded.read()

    if st.button("Convert", use_container_width=True):
        with st.spinner("Memproses PDF..."):
            try:
                xlsx_bytes, log_text = convert_pdf_bytes_to_excel_bytes(pdf_bytes)

                st.success("Sukses! Silakan download Excel.")
                st.download_button(
                    label="Download Excel",
                    data=xlsx_bytes,
                    file_name=uploaded.name.replace(".pdf", "") + "_KOPRA.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                )

                with st.expander("Lihat log debug / skip"):
                    st.text(log_text if log_text.strip() else "(tidak ada log)")

                st.download_button(
                    label="Download Log (.txt)",
                    data=(log_text or ""),
                    file_name=uploaded.name.replace(".pdf", "") + "_log.txt",
                    mime="text/plain",
                    use_container_width=True,
                )

            except Exception as e:
                st.error(f"Gagal: {type(e).__name__}: {e}")

st.divider()
st.caption("Output kolom: Posting Date, Remark, Reference No., Debit, Credit, Balance.")
st.caption("Jangan lupa Crosscheck Kembali dengan PDF yang ada ya!.")
