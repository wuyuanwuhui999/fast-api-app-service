import java.util.List;

import com.player.music.utils.MusicSmartSqlBuilder;

/** 打印 Java 侧拼装的完整 SQL，用于与 Python build_music_base_sql 逐字比对 */
public class VerifyFullSqlJava {
    public static void main(String[] args) {
        for (String cond : args) {
            String sql = MusicSmartSqlBuilder.baseSql(cond);
            System.out.println(sql.replace("\n", "\\n"));
        }
    }
}
