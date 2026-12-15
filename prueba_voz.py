import os
from gtts import gTTS

gTTS(text="Hola, esto es una prueba de voz", lang="es", tld="com.ar").save("prueba.mp3")
os.startfile("prueba.mp3")  # lo abre con tu reproductor de Windows
