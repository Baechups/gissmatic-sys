"""View chat (v1.10.90) — semua pengguna yang sudah login; ruang dibatasi `chat.rooms(user)`."""
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import audit, chat
from .models import ChatMessage


def _payload(request, key):
    """Isi panel untuk satu ruang + tandai dibaca. `sig` berubah hanya bila tampilan perlu digambar ulang."""
    user = request.user
    room_list = chat.rooms(user)
    room = next((r for r in room_list if r["key"] == key), room_list[0])
    msgs = chat.messages(user, room)
    if msgs:
        chat.mark_read(user, room["key"], msgs[-1]["id"])
    counts = chat.unread(user, room_list)
    for r in room_list:
        r["unread"], r["on"] = counts[r["key"]], r["key"] == room["key"]
    sig = "|".join([room["key"], str(msgs[-1]["id"] if msgs else 0), str(len(msgs)), str(sum(m["gone"] for m in msgs)),
                    ",".join(str(counts[r["key"]]) for r in room_list), str(timezone.localdate())])
    html = render_to_string("partials/chat_panel.html", {"rooms": room_list, "msgs": msgs}, request)
    return JsonResponse({"room": room["key"], "label": room["label"], "sig": sig, "html": html, "badge": sum(counts.values())})


@require_GET
def chat_panel(request):
    return _payload(request, request.GET.get("room", chat.ALL))


@require_GET
def chat_count(request):
    return JsonResponse({"badge": chat.badge(request.user)})


@require_POST
def chat_send(request):
    room = chat.room_for(request.user, request.POST.get("room", ""))
    if room is None:
        return JsonResponse({"error": "Ruang chat ini bukan untuk Anda."}, status=403)
    text = request.POST.get("text", "").replace("\r\n", "\n").strip()
    if not text:
        return JsonResponse({"error": "Pesan kosong."}, status=400)
    if len(text) > chat.MAX_LEN:
        return JsonResponse({"error": f"Pesan terlalu panjang (maks. {chat.MAX_LEN} huruf)."}, status=400)
    if chat.too_fast(request.user):
        return JsonResponse({"error": "Terlalu banyak pesan. Coba lagi sebentar."}, status=429)
    ChatMessage.objects.create(user=request.user, branch_id=room["branch_id"], text=text)
    chat.push_new(request.user, room, text)
    return _payload(request, room["key"])


@require_POST
def chat_delete(request, pk):
    """Hapus pesan: pengirimnya sendiri, atau Owner/Admin. Isi pesan dikosongkan; barisnya tinggal sebagai penanda."""
    m = get_object_or_404(ChatMessage, pk=pk)
    key = str(m.branch_id) if m.branch_id else chat.ALL
    if chat.room_for(request.user, key) is None or not (m.user_id == request.user.pk or chat.can_moderate(request.user)):
        return JsonResponse({"error": "Anda tidak boleh menghapus pesan ini."}, status=403)
    if not m.deleted_at:
        if m.user_id != request.user.pk:
            audit.log(request.user, "chat.hapus", obj=m, data={"pengirim": m.user.username if m.user else "", "ruang": key})
        m.text, m.deleted_at, m.deleted_by = "", timezone.now(), request.user
        m.save(update_fields=["text", "deleted_at", "deleted_by"])
    return _payload(request, key)
