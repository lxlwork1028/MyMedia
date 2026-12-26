package com.mymedia.client.ui

import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import androidx.recyclerview.widget.RecyclerView
import coil.load
import coil.transform.RoundedCornersTransformation
import com.mymedia.client.data.Actor
import com.mymedia.client.data.ApiClient
import com.mymedia.client.data.DownloadItem
import com.mymedia.client.data.FacetItem
import com.mymedia.client.data.Formatters
import com.mymedia.client.data.Movie
import com.mymedia.client.databinding.ItemActorBinding
import com.mymedia.client.databinding.ItemDownloadBinding
import com.mymedia.client.databinding.ItemFacetBinding
import com.mymedia.client.databinding.ItemMovieBinding
import java.io.File

class MovieAdapter(
    private val api: ApiClient,
    private val onClick: (Movie) -> Unit,
) : RecyclerView.Adapter<MovieAdapter.VH>() {

    private var items: List<Movie> = emptyList()

    fun submit(list: List<Movie>) {
        items = list
        notifyDataSetChanged()
    }

    fun updateSingle(updated: Movie) {
        val idx = items.indexOfFirst { it.id == updated.id }
        if (idx >= 0) {
            val mut = items.toMutableList()
            mut[idx] = updated
            items = mut
            notifyItemChanged(idx)
        }
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): VH {
        val b = ItemMovieBinding.inflate(LayoutInflater.from(parent.context), parent, false)
        return VH(b)
    }

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: VH, position: Int) {
        val m = items[position]
        val b = holder.b
        b.tvCode.text = m.code.ifBlank { "未识别番号" }
        b.tvTitle.text = m.displayTitle
        b.tvMeta.text = m.actorsLine.ifBlank { m.releaseDate.ifBlank { Formatters.bytes(m.fileSize) } }

        b.badgeSub.visibility = if (m.showSubBadge) View.VISIBLE else View.GONE
        b.badgeQuality.visibility = if (m.quality.isNotBlank()) View.VISIBLE else View.GONE
        b.badgeQuality.text = m.quality
        b.badgeFav.visibility = if (m.isFavorite) View.VISIBLE else View.GONE
        b.badgeWarn.visibility = if (!m.scraped) View.VISIBLE else View.GONE

        val pct = m.watchPercent
        if (pct > 2) {
            b.watchProgress.visibility = View.VISIBLE
            b.watchProgress.progress = pct
        } else {
            b.watchProgress.visibility = View.GONE
        }

        if (m.hasPoster) {
            b.tvPlaceholderCode.visibility = View.GONE
            b.ivPoster.load(api.posterUrl(m)) {
                crossfade(true)
            }
        } else {
            b.ivPoster.setImageDrawable(null)
            b.tvPlaceholderCode.visibility = View.VISIBLE
            b.tvPlaceholderCode.text = m.code.ifBlank { "无封面" }
        }

        b.root.setOnClickListener { onClick(m) }
    }

    class VH(val b: ItemMovieBinding) : RecyclerView.ViewHolder(b.root)
}

class ActorAdapter(
    private val api: ApiClient,
    private val onClick: (Actor) -> Unit,
) : RecyclerView.Adapter<ActorAdapter.VH>() {

    private var items: List<Actor> = emptyList()

    fun submit(list: List<Actor>) {
        items = list
        notifyDataSetChanged()
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): VH {
        val b = ItemActorBinding.inflate(LayoutInflater.from(parent.context), parent, false)
        return VH(b)
    }

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: VH, position: Int) {
        val a = items[position]
        val b = holder.b
        b.tvName.text = a.name
        b.tvCount.text = "${a.movieCount} 部作品"
        b.tvInitial.text = a.name.take(1)
        if (a.aliases.isNotEmpty()) {
            b.tvAlias.visibility = View.VISIBLE
            b.tvAlias.text = "别名：${a.aliases.joinToString("/")}"
        } else {
            b.tvAlias.visibility = View.GONE
        }

        if (a.hasAvatar) {
            b.ivAvatar.visibility = View.VISIBLE
            b.ivAvatar.load(api.actorAvatarUrl(a.id)) {
                transformations(RoundedCornersTransformation(22f))
                crossfade(true)
            }
        } else {
            b.ivAvatar.setImageDrawable(null)
            b.ivAvatar.visibility = View.GONE
        }

        b.root.setOnClickListener { onClick(a) }
    }

    class VH(val b: ItemActorBinding) : RecyclerView.ViewHolder(b.root)
}

class FacetAdapter(
    private val onClick: (FacetItem) -> Unit,
) : RecyclerView.Adapter<FacetAdapter.VH>() {

    private var items: List<FacetItem> = emptyList()

    fun submit(list: List<FacetItem>) {
        items = list
        notifyDataSetChanged()
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): VH {
        val b = ItemFacetBinding.inflate(LayoutInflater.from(parent.context), parent, false)
        return VH(b)
    }

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: VH, position: Int) {
        val item = items[position]
        holder.b.tvName.text = item.name
        holder.b.tvCount.text = item.count.toString()
        holder.b.root.setOnClickListener { onClick(item) }
    }

    class VH(val b: ItemFacetBinding) : RecyclerView.ViewHolder(b.root)
}

class DownloadAdapter(
    private val onPrimaryAction: (DownloadItem) -> Unit,
    private val onDelete: (DownloadItem) -> Unit,
) : RecyclerView.Adapter<DownloadAdapter.VH>() {

    private var items: List<DownloadItem> = emptyList()

    fun submit(list: List<DownloadItem>) {
        items = list
        notifyDataSetChanged()
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): VH {
        val b = ItemDownloadBinding.inflate(LayoutInflater.from(parent.context), parent, false)
        return VH(b)
    }

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: VH, position: Int) {
        val d = items[position]
        val b = holder.b
        b.tvCode.text = d.code.ifBlank { "离线影片" }
        b.tvTitle.text = d.title

        val pFile = if (d.posterPath.isNotBlank()) File(d.posterPath) else null
        if (pFile?.isFile == true) {
            b.ivPoster.load(pFile) { crossfade(false) }
        } else if (d.posterUrlHint.isNotBlank()) {
            b.ivPoster.load(d.posterUrlHint) { crossfade(false) }
        } else {
            b.ivPoster.setImageDrawable(null)
        }

        val sizeTxt = if (d.totalBytes > 0) {
            "${Formatters.bytes(d.downloadedBytes)} / ${Formatters.bytes(d.totalBytes)}"
        } else {
            Formatters.bytes(d.downloadedBytes)
        }

        when (d.status) {
            "completed" -> {
                b.tvStatus.text = "已缓存 · ${Formatters.bytes(d.downloadedBytes)}${if (d.hasSubtitle) " · 含中字" else ""}"
                b.pbDownload.visibility = View.GONE
                b.btnAction.text = "离线播放"
            }
            "downloading" -> {
                val spd = if (d.speedBps > 0) " · ${Formatters.bytes(d.speedBps)}/s" else ""
                b.tvStatus.text = "下载中 ${d.progressPercent}% · $sizeTxt$spd"
                b.pbDownload.visibility = View.VISIBLE
                b.pbDownload.progress = d.progressPercent
                b.btnAction.text = "暂停"
            }
            "queued" -> {
                b.tvStatus.text = "等待下载 · $sizeTxt"
                b.pbDownload.visibility = View.VISIBLE
                b.pbDownload.progress = d.progressPercent
                b.btnAction.text = "暂停"
            }
            "paused" -> {
                b.tvStatus.text = "已暂停 ${d.progressPercent}% · $sizeTxt"
                b.pbDownload.visibility = View.VISIBLE
                b.pbDownload.progress = d.progressPercent
                b.btnAction.text = "继续"
            }
            else -> {
                b.tvStatus.text = "下载失败：${d.error.ifBlank { "网络错误" }}"
                b.pbDownload.visibility = View.VISIBLE
                b.pbDownload.progress = d.progressPercent
                b.btnAction.text = "重试"
            }
        }

        b.btnAction.setOnClickListener { onPrimaryAction(d) }
        b.btnDelete.setOnClickListener { onDelete(d) }
    }

    class VH(val b: ItemDownloadBinding) : RecyclerView.ViewHolder(b.root)
}
